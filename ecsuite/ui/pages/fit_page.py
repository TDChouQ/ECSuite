# -*- coding: utf-8 -*-
"""
EIS 等效电路拟合页（Spec 第 6 节）。

布局：
- 左栏（约 380 px，可独立滚动）：数据导入与谱列表、电路模板 / 自定义 CDC、拟合设置、
  分界点（自动/手动）、参数表与诊断提示（警告/提示/RMS 残差%）、拟合/批量/导出按钮
- 右栏（标签页）：谱图（Nyquist + Bode + 残差，可拖动分界点）、参数趋势（点击跳转）、核对（KK、DRT）、日志
- 联动：支持接收原位 EIS 分段页送入的 DRT 输入文件夹（receive_link）
"""
from __future__ import annotations

import json
import math
import os
import re
from collections.abc import Sequence
from pathlib import Path
from typing import Any, Optional, Union

import numpy as np
from PyQt5 import QtCore, QtGui, QtWidgets
from PyQt5.QtCore import Qt

from ...core.eisfit.batch import FitSettings, run_batch
from ...core.eisfit.circuit import CDCParseError, Circuit, Spectrum, TEMPLATES, parse_cdc
from ...core.eisfit.data import load_spectra
from ...core.eisfit.export import export_results
from ...core.eisfit.fit import AUTO_CANDIDATES, AUTO_W_FALLBACK, FitResult, _build_mask, fit_spectrum
from ...core.eisfit.guess import ArcSplit, detect_arcs, initial_guess
from .. import theme
from ..fit_check import CheckTab
from ..fit_plot import SpectrumPlotCanvas, TrendPlotCanvas
from ..widgets import (
    Banner,
    Card,
    LogView,
    Msg,
    Page,
    Switch,
    button,
    hline,
    log_card,
    muted,
    reveal_in_explorer,
    set_kind,
)
from ..workers import FuncWorker

SIGN_CHOICES = [
    ("自动判断", "auto"),
    ("保持不变", "keep"),
    ("取反（−Z″）", "flip"),
]
WEIGHT_CHOICES = [
    ("模值加权（默认）", "modulus"),
    ("比例加权", "proportional"),
    ("不加权", "unit"),
]
_AUTO_RESULT_KEYS = frozenset(AUTO_CANDIDATES) | frozenset(AUTO_W_FALLBACK.values())
_ALIAS_ORDER = ("Rs", "Rsei", "R_HF", "R_MF", "Rct")
_DATA_EXTS = (".txt", ".csv", ".xlsx", ".xls")
_MAX_RECENT_CUSTOM = 10


def _normalize_f_range(
    f_range: Optional[tuple[Optional[float], Optional[float]]],
) -> Optional[tuple[Optional[float], Optional[float]]]:
    if f_range is None:
        return None
    lo, hi = f_range
    lo_f = float(lo) if lo is not None else None
    hi_f = float(hi) if hi is not None else None
    if lo_f is None and hi_f is None:
        return None
    return (lo_f, hi_f)


def _same_f_range(
    a: Optional[tuple[Optional[float], Optional[float]]],
    b: Optional[tuple[Optional[float], Optional[float]]],
) -> bool:
    na = _normalize_f_range(a)
    nb = _normalize_f_range(b)
    if na is None or nb is None:
        return na is nb
    for x, y in zip(na, nb):
        if x is None or y is None:
            if x is not y:
                return False
        elif not math.isclose(x, y, rel_tol=1e-9, abs_tol=1e-12):
            return False
    return True


def _fmt_val(v: float) -> str:
    if not math.isfinite(v):
        return "—"
    if v == 0.0:
        return "0"
    av = abs(v)
    if av >= 1e4 or av < 1e-3:
        return f"{v:.3e}"
    return f"{v:.4g}"


def _compute_spec_keys(spectra: Sequence[Spectrum], start_counts: Optional[dict[tuple[str, str], int]] = None) -> list[tuple[str, str, int]]:
    """为每条谱生成稳定的 (group, name, 出现次序) 标识，用于删谱和重开工程时精确对应。"""
    counts: dict[tuple[str, str], int] = dict(start_counts or {})
    keys: list[tuple[str, str, int]] = []
    for sp in spectra:
        pair = (sp.group or "", sp.name or "")
        occ = counts.get(pair, 0)
        counts[pair] = occ + 1
        keys.append((pair[0], pair[1], occ))
    return keys


class FitPage(Page):
    """等效电路拟合页面。"""

    back_to_eis = QtCore.pyqtSignal()
    send_to_arrhenius = QtCore.pyqtSignal(dict)

    def __init__(self, settings: QtCore.QSettings):
        super().__init__(
            "EIS 拟合",
            "等效电路复数非线性最小二乘拟合：导入阻抗谱 → 选择模板或自定义电路 → 自动/手动分界 → 单谱或批量拟合与导出。",
        )
        self.settings = settings
        self.worker: Optional[FuncWorker] = None
        self._worker_mode: str = ""  # "single" | "batch" | "export" | "check"
        self.last_zip: Optional[str] = None

        self.spectra: list[Spectrum] = []
        self.results: list[Optional[FitResult]] = []
        self.kk: Optional[list] = None          # KK 检验结果，和 spectra 等长
        self.drt_cmp: Optional[Any] = None      # 和 DRT 对照的结果（eis_crosscheck.DRTCompare）
        self.overrides: dict[int, dict[str, Any]] = {}
        self._auto_splits: dict[int, ArcSplit] = {}
        self._spec_keys: list[tuple[str, str, int]] = []
        self._current_pos: int = -1
        self._source_name: str = "EIS"
        self._last_import_sources: list[str] = []
        self._from_eis_link: bool = False
        self._link_source: str = ""
        self._pending_link_state: Optional[dict[str, Any]] = None
        self._recent_custom: list[str] = []
        self._syncing_ui: bool = False
        self._last_has_inductor: Optional[bool] = None
        self._export_mismatches: int = 0

        self.setAcceptDrops(True)

        # 顶部横幅（联动来源 + 操作结果提示）
        self.link_banner = Banner()
        self.body.addWidget(self.link_banner)
        self.banner = Banner()
        self.body.addWidget(self.banner)

        # 主体：左右分栏（左栏约 380 px，右栏自适应标签页）
        splitter = QtWidgets.QSplitter(Qt.Horizontal)
        splitter.setChildrenCollapsible(False)
        splitter.setMinimumHeight(560)
        self.body.addWidget(splitter, 1)

        # ---------------- 左栏容器（顶部独立滚动区 + 底部固定运行/导出栏）
        left_wrap = QtWidgets.QWidget()
        left_wrap.setMinimumWidth(370)
        left_wrap.setMaximumWidth(480)
        left_outer = QtWidgets.QVBoxLayout(left_wrap)
        left_outer.setContentsMargins(0, 0, 6, 0)
        left_outer.setSpacing(8)

        left_scroll = QtWidgets.QScrollArea()
        left_scroll.setWidgetResizable(True)
        left_scroll.setFrameShape(QtWidgets.QFrame.NoFrame)
        left_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        left_content = QtWidgets.QWidget()
        left_content.setObjectName("PageBody")
        self._left_lay = QtWidgets.QVBoxLayout(left_content)
        self._left_lay.setContentsMargins(0, 0, 10, 4)
        self._left_lay.setSpacing(10)
        left_scroll.setWidget(left_content)
        left_outer.addWidget(left_scroll, 1)

        # ① 数据卡片
        self._build_data_card()
        # ② 电路卡片
        self._build_circuit_card()
        # ③ 拟合设置卡片
        self._build_settings_card()
        # ④ 分界点与参数表卡片
        self._build_params_card()
        self._left_lay.addStretch(1)

        # 底部运行与导出操作卡片（固定可见）
        self._build_action_bar(left_outer)

        splitter.addWidget(left_wrap)

        # ---------------- 右栏：标签页（谱图 / 参数趋势 / 日志）
        self.tabs = QtWidgets.QTabWidget()
        self.tabs.setMinimumWidth(460)

        # Tab 0：谱图
        plot_tab = QtWidgets.QWidget()
        pl = QtWidgets.QVBoxLayout(plot_tab)
        pl.setContentsMargins(8, 8, 8, 8)
        pl.setSpacing(4)
        self.spec_plot = SpectrumPlotCanvas()
        self.spec_plot.split_changed.connect(self._on_plot_split_changed)
        self.spec_plot.split_dragging.connect(self._on_plot_split_dragging)
        pl.addWidget(self.spec_plot, 1)
        self.tabs.addTab(plot_tab, "谱图")

        # Tab 1：参数趋势
        trend_tab = QtWidgets.QWidget()
        tl = QtWidgets.QVBoxLayout(trend_tab)
        tl.setContentsMargins(10, 10, 10, 8)
        tl.setSpacing(8)
        trend_head = QtWidgets.QHBoxLayout()
        trend_head.setSpacing(10)
        trend_head.addWidget(QtWidgets.QLabel("显示参数："))
        self._trend_checks_lay = QtWidgets.QHBoxLayout()
        self._trend_checks_lay.setSpacing(10)
        trend_head.addLayout(self._trend_checks_lay)
        trend_head.addStretch(1)
        self.bt_to_arr = button("求活化能 →", "link", on_click=self.send_arrhenius,
                                tip="把各条谱的弧电阻送到“活化能”页，适合同一电池在不同温度下测的谱")
        trend_head.addWidget(self.bt_to_arr)
        self._trend_checks: dict[str, QtWidgets.QCheckBox] = {}
        tl.addLayout(trend_head)
        self.trend_plot = TrendPlotCanvas()
        self.trend_plot.spectrum_clicked.connect(self._on_trend_point_clicked)
        tl.addWidget(self.trend_plot, 1)
        self.tabs.addTab(trend_tab, "参数趋势")

        # Tab 2：核对（KK 检验、和 DRT 对照）
        self.check_tab = CheckTab()
        self.check_tab.run_kk.connect(self.run_kk)
        self.check_tab.run_drt.connect(self.run_drt_compare)
        self.check_tab.selected.connect(self._select_spectrum)
        self.tabs.addTab(self.check_tab, "核对")

        # Tab 3：日志（沿用 log_card）
        log_tab = QtWidgets.QWidget()
        ll = QtWidgets.QVBoxLayout(log_tab)
        ll.setContentsMargins(8, 8, 8, 8)
        self.log = LogView(min_height=200)
        ll.addWidget(log_card(self.log), 1)
        self.tabs.addTab(log_tab, "日志")

        splitter.addWidget(self.tabs)
        splitter.setSizes([410, 600])
        splitter.setStretchFactor(0, 0)
        splitter.setStretchFactor(1, 1)

        # 收集运行时需禁用的交互控件
        self._lock_widgets: list[QtWidgets.QWidget] = [
            self.bt_import_files,
            self.bt_import_folder,
            self.bt_del_spec,
            self.bt_clear_spec,
            self.cb_sign,
            self.tbl_spectra,
            self.cb_template,
            self.cb_custom_cdc,
            self.cb_weight,
            self.ed_fmin,
            self.ed_fmax,
            self.sw_excl_ind,
            self.bt_reset_splits,
            self.tbl_params,
            self.bt_reguess,
            self.bt_use_fit,
            self.bt_fit_one,
            self.bt_export,
            self.sw_origin,
            self.bt_to_arr,
            self.check_tab.bt_kk,
            self.check_tab.bt_drt,
        ]

        self._load_settings()
        self._on_template_changed()
        self._sync_action_buttons()

    # ================================================================== UI 构建
    def _build_data_card(self) -> None:
        card = Card("数据", "支持拖入文件或文件夹")
        row = QtWidgets.QHBoxLayout()
        row.setSpacing(6)
        self.bt_import_files = button("导入文件…", on_click=self._pick_files)
        self.bt_import_folder = button("导入文件夹…", on_click=self._pick_folder)
        self.bt_del_spec = button("删除", "ghost", on_click=self.remove_current_spectrum)
        self.bt_clear_spec = button("清空", "ghost", on_click=self.clear_spectra)
        for b in (self.bt_import_files, self.bt_import_folder):
            b.setStyleSheet("padding: 5px 10px;")
        for b in (self.bt_del_spec, self.bt_clear_spec):
            b.setStyleSheet("padding: 4px 6px;")
        row.addWidget(self.bt_import_files)
        row.addWidget(self.bt_import_folder)
        row.addStretch(1)
        row.addWidget(self.bt_del_spec)
        row.addWidget(self.bt_clear_spec)
        card.add(row)

        sign_row = QtWidgets.QHBoxLayout()
        sign_row.setSpacing(8)
        sign_row.addWidget(QtWidgets.QLabel("虚部符号"))
        self.cb_sign = QtWidgets.QComboBox()
        for text, key in SIGN_CHOICES:
            self.cb_sign.addItem(text, key)
        self.cb_sign.currentIndexChanged.connect(self._on_sign_changed)
        sign_row.addWidget(self.cb_sign, 1)
        self.lb_spec_count = muted("0 条谱", wrap=False)
        sign_row.addWidget(self.lb_spec_count)
        card.add(sign_row)

        self.tbl_spectra = QtWidgets.QTableWidget(0, 4)
        self.tbl_spectra.setHorizontalHeaderLabels(["#", "分组 / 名称", "电位", "状态"])
        self.tbl_spectra.setSelectionBehavior(QtWidgets.QAbstractItemView.SelectRows)
        self.tbl_spectra.setSelectionMode(QtWidgets.QAbstractItemView.SingleSelection)
        self.tbl_spectra.setEditTriggers(QtWidgets.QAbstractItemView.NoEditTriggers)
        self.tbl_spectra.verticalHeader().setVisible(False)
        self.tbl_spectra.verticalHeader().setDefaultSectionSize(24)
        self.tbl_spectra.setAlternatingRowColors(True)
        self.tbl_spectra.setMinimumHeight(110)
        self.tbl_spectra.setMaximumHeight(160)
        hh = self.tbl_spectra.horizontalHeader()
        hh.setSectionResizeMode(0, QtWidgets.QHeaderView.ResizeToContents)
        hh.setSectionResizeMode(1, QtWidgets.QHeaderView.Stretch)
        hh.setSectionResizeMode(2, QtWidgets.QHeaderView.ResizeToContents)
        hh.setSectionResizeMode(3, QtWidgets.QHeaderView.ResizeToContents)
        self.tbl_spectra.currentCellChanged.connect(self._on_spectrum_row_changed)
        card.add(self.tbl_spectra)
        self._left_lay.addWidget(card)

    def _build_circuit_card(self) -> None:
        card = Card("等效电路")
        self.cb_template = QtWidgets.QComboBox()
        for key, tmpl in TEMPLATES.items():
            self.cb_template.addItem(tmpl.label, key)
        self.cb_template.currentIndexChanged.connect(self._on_template_changed)
        card.add(self.cb_template)

        # 预置模板 CDC 显示
        self.lb_cdc = QtWidgets.QLabel("")
        self.lb_cdc.setObjectName("Formula")
        self.lb_cdc.setTextInteractionFlags(Qt.TextSelectableByMouse)
        card.add(self.lb_cdc)

        # 自定义 CDC 输入区（仅选“自定义…”时显示）
        self.custom_box = QtWidgets.QWidget()
        cl = QtWidgets.QVBoxLayout(self.custom_box)
        cl.setContentsMargins(0, 0, 0, 0)
        cl.setSpacing(6)
        self.cb_custom_cdc = QtWidgets.QComboBox()
        self.cb_custom_cdc.setEditable(True)
        self.cb_custom_cdc.setInsertPolicy(QtWidgets.QComboBox.NoInsert)
        if self.cb_custom_cdc.lineEdit() is not None:
            self.cb_custom_cdc.lineEdit().setPlaceholderText("例如：R(QR)(Q(RWo)) 或 R(Q[RW])")
        self.cb_custom_cdc.editTextChanged.connect(self._on_custom_cdc_changed)
        cl.addWidget(self.cb_custom_cdc)
        self.lb_custom_status = QtWidgets.QLabel("")
        self.lb_custom_status.setWordWrap(True)
        cl.addWidget(self.lb_custom_status)
        self.custom_box.hide()
        card.add(self.custom_box)

        self.lb_tmpl_desc = muted("")
        card.add(self.lb_tmpl_desc)
        self._left_lay.addWidget(card)

    def _build_settings_card(self) -> None:
        card = Card("拟合设置")
        row = QtWidgets.QHBoxLayout()
        row.setSpacing(8)
        row.addWidget(QtWidgets.QLabel("权重"))
        self.cb_weight = QtWidgets.QComboBox()
        for text, key in WEIGHT_CHOICES:
            self.cb_weight.addItem(text, key)
        self.cb_weight.currentIndexChanged.connect(self._on_fit_setting_changed)
        row.addWidget(self.cb_weight, 1)
        card.add(row)

        frow = QtWidgets.QHBoxLayout()
        frow.setSpacing(6)
        frow.addWidget(QtWidgets.QLabel("频率 (Hz)"))
        self.ed_fmin = QtWidgets.QLineEdit()
        self.ed_fmin.setPlaceholderText("下限(不限)")
        self.ed_fmin.editingFinished.connect(self._on_fit_setting_changed)
        self.ed_fmax = QtWidgets.QLineEdit()
        self.ed_fmax.setPlaceholderText("上限(不限)")
        self.ed_fmax.editingFinished.connect(self._on_fit_setting_changed)
        frow.addWidget(self.ed_fmin, 1)
        frow.addWidget(QtWidgets.QLabel("–"))
        frow.addWidget(self.ed_fmax, 1)
        card.add(frow)

        self.sw_excl_ind = Switch("排除高频感抗点（Z″ > 0）", True)
        self.sw_excl_ind.toggled.connect(self._on_fit_setting_changed)
        card.add(self.sw_excl_ind)
        self._left_lay.addWidget(card)

    def _build_params_card(self) -> None:
        card = Card("分界点与参数")

        # 分界点控制条
        sp_head = QtWidgets.QHBoxLayout()
        sp_head.setSpacing(6)
        sp_head.addWidget(QtWidgets.QLabel("分界点"))
        self.lb_split_mode = muted("自动", wrap=False)
        sp_head.addWidget(self.lb_split_mode, 1)
        self.bt_reset_splits = button("重置为自动", "link", on_click=self.reset_current_splits)
        sp_head.addWidget(self.bt_reset_splits)
        card.add(sp_head)

        self._split_spins: list[QtWidgets.QSpinBox] = []
        self._split_freq_labels: list[QtWidgets.QLabel] = []
        self._split_bar_widget = QtWidgets.QWidget()
        self._split_bar_lay = QtWidgets.QVBoxLayout(self._split_bar_widget)
        self._split_bar_lay.setContentsMargins(0, 0, 0, 0)
        self._split_bar_lay.setSpacing(4)
        card.add(self._split_bar_widget)

        card.add(muted("分界点只影响初值，不删除数据；也可在 Nyquist 图上拖动调整。"))
        card.add(hline())

        # 参数表（6 列：参数、初值、固定、拟合值、误差%、单位）
        self.tbl_params = QtWidgets.QTableWidget(0, 6)
        self.tbl_params.setHorizontalHeaderLabels(["参数", "初值", "固定", "拟合值", "误差%", "单位"])
        self.tbl_params.verticalHeader().setVisible(False)
        self.tbl_params.verticalHeader().setDefaultSectionSize(25)
        self.tbl_params.setAlternatingRowColors(True)
        self.tbl_params.setMinimumHeight(170)
        self.tbl_params.setMaximumHeight(260)
        ph = self.tbl_params.horizontalHeader()
        ph.setSectionResizeMode(0, QtWidgets.QHeaderView.ResizeToContents)
        ph.setSectionResizeMode(1, QtWidgets.QHeaderView.Stretch)
        ph.setSectionResizeMode(2, QtWidgets.QHeaderView.ResizeToContents)
        ph.setSectionResizeMode(3, QtWidgets.QHeaderView.Stretch)
        ph.setSectionResizeMode(4, QtWidgets.QHeaderView.ResizeToContents)
        ph.setSectionResizeMode(5, QtWidgets.QHeaderView.ResizeToContents)
        self.tbl_params.itemChanged.connect(self._on_param_item_changed)
        card.add(self.tbl_params)

        # 初值按钮行
        brow = QtWidgets.QHBoxLayout()
        brow.setSpacing(8)
        self.bt_reguess = button("重新估初值", on_click=lambda: self.reguess_current(keep_fixed=True))
        self.bt_use_fit = button("用拟合值作初值", on_click=self.use_fit_as_init)
        brow.addWidget(self.bt_reguess, 1)
        brow.addWidget(self.bt_use_fit, 1)
        card.add(brow)

        # 诊断区（自动选型、均方根残差%、橙色警告、灰色提示）
        self.lb_auto_choice = QtWidgets.QLabel("")
        self.lb_auto_choice.setWordWrap(True)
        self.lb_auto_choice.hide()
        card.add(self.lb_auto_choice)

        self.lb_fit_summary = muted("")
        self.lb_fit_summary.hide()
        card.add(self.lb_fit_summary)

        self.lb_warnings = QtWidgets.QLabel("")
        self.lb_warnings.setWordWrap(True)
        self.lb_warnings.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.lb_warnings.hide()
        card.add(self.lb_warnings)

        self.lb_notes = QtWidgets.QLabel("")
        self.lb_notes.setWordWrap(True)
        self.lb_notes.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.lb_notes.hide()
        card.add(self.lb_notes)

        self._left_lay.addWidget(card)

    def _build_action_bar(self, parent_lay: QtWidgets.QVBoxLayout) -> None:
        card = Card()
        prow = QtWidgets.QHBoxLayout()
        prow.setSpacing(8)
        self.pbar = QtWidgets.QProgressBar()
        self.pbar.setRange(0, 1)
        self.pbar.setValue(0)
        self.lb_prog = muted("", wrap=False)
        prow.addWidget(self.pbar, 1)
        prow.addWidget(self.lb_prog)
        card.add(prow)

        r1 = QtWidgets.QHBoxLayout()
        r1.setSpacing(8)
        self.bt_fit_one = button("拟合当前谱", "primary", on_click=self.fit_current)
        self.bt_fit_batch = button("批量拟合全部", "accent-outline", on_click=self.fit_batch_or_stop)
        r1.addWidget(self.bt_fit_one, 1)
        r1.addWidget(self.bt_fit_batch, 1)
        card.add(r1)

        r2 = QtWidgets.QHBoxLayout()
        r2.setSpacing(8)
        self.bt_export = button("导出结果…", on_click=lambda: self.export_zip())
        self.sw_origin = Switch("导出 Origin 脚本", True)
        self.sw_origin.toggled.connect(self._save_settings)
        r2.addWidget(self.bt_export)
        r2.addWidget(self.sw_origin, 1)
        card.add(r2)
        parent_lay.addWidget(card)

    # ================================================================== 设置读写（fit/*）
    def _load_settings(self) -> None:
        s = self.settings
        self._syncing_ui = True
        try:
            tmpl = s.value("fit/template", "auto")
            idx = self.cb_template.findData(tmpl)
            self.cb_template.setCurrentIndex(max(idx, 0))

            w = s.value("fit/weighting", "modulus")
            w_idx = self.cb_weight.findData(w)
            self.cb_weight.setCurrentIndex(max(w_idx, 0))

            self.ed_fmin.setText(str(s.value("fit/f_min", "") or ""))
            self.ed_fmax.setText(str(s.value("fit/f_max", "") or ""))
            self.sw_excl_ind.setChecked(s.value("fit/exclude_inductive", True, type=bool))

            sign = s.value("fit/zim_sign", "auto")
            s_idx = self.cb_sign.findData(sign)
            self.cb_sign.setCurrentIndex(max(s_idx, 0))

            self.sw_origin.setChecked(s.value("fit/origin", True, type=bool))

            raw_recent = s.value("fit/recent_custom_cdcs", "") or "[]"
            try:
                lst = json.loads(raw_recent)
                self._recent_custom = [str(x) for x in lst if isinstance(x, str) and x.strip()][:_MAX_RECENT_CUSTOM]
            except Exception:
                self._recent_custom = []
            self._rebuild_custom_combo()
        finally:
            self._syncing_ui = False

    def _save_settings(self, *_) -> None:
        if self._syncing_ui:
            return
        s = self.settings
        s.setValue("fit/template", self.cb_template.currentData())
        s.setValue("fit/weighting", self.cb_weight.currentData())
        s.setValue("fit/f_min", self.ed_fmin.text().strip())
        s.setValue("fit/f_max", self.ed_fmax.text().strip())
        s.setValue("fit/exclude_inductive", self.sw_excl_ind.isChecked())
        s.setValue("fit/zim_sign", self.cb_sign.currentData())
        s.setValue("fit/origin", self.sw_origin.isChecked())
        s.setValue("fit/recent_custom_cdcs", json.dumps(self._recent_custom[:_MAX_RECENT_CUSTOM], ensure_ascii=False))

    def _rebuild_custom_combo(self, current_text: Optional[str] = None) -> None:
        cur = self.cb_custom_cdc.currentText() if current_text is None else current_text
        self.cb_custom_cdc.blockSignals(True)
        self.cb_custom_cdc.clear()
        for item in self._recent_custom:
            self.cb_custom_cdc.addItem(item)
        if cur:
            self.cb_custom_cdc.setEditText(cur)
        elif self._recent_custom:
            self.cb_custom_cdc.setCurrentIndex(0)
        self.cb_custom_cdc.blockSignals(False)

    def _remember_custom_cdc(self, cdc: str) -> None:
        c = cdc.strip()
        if not c:
            return
        self._recent_custom = [c] + [x for x in self._recent_custom if x != c]
        self._recent_custom = self._recent_custom[:_MAX_RECENT_CUSTOM]
        self._rebuild_custom_combo(current_text=c)
        self._save_settings()

    # ================================================================== 数据导入与联动
    def _pick_files(self) -> None:
        start = self.settings.value("fit/last_dir", "") or ""
        paths, _ = QtWidgets.QFileDialog.getOpenFileNames(
            self,
            "导入 EIS 数据文件",
            start,
            "EIS 数据 (*.txt *.csv *.xlsx *.xls);;所有文件 (*.*)",
        )
        if paths:
            self.settings.setValue("fit/last_dir", os.path.dirname(paths[0]))
            self.load_from_paths(paths, append=False)

    def _pick_folder(self) -> None:
        start = self.settings.value("fit/last_dir", "") or ""
        folder = QtWidgets.QFileDialog.getExistingDirectory(self, "导入 EIS 数据文件夹", start)
        if folder:
            self.settings.setValue("fit/last_dir", folder)
            self.load_from_paths([folder], append=False)

    def load_from_paths(self, paths: list[Union[str, Path]], *, append: bool = False, source_label: Optional[str] = None) -> int:
        """载入一个或多个文件/文件夹到拟合列表，返回新增条数。"""
        if not paths:
            return 0
        sign = str(self.cb_sign.currentData() or "auto")
        loaded: list[Spectrum] = []
        for p in paths:
            try:
                loaded.extend(load_spectra(p, log=self.log.append, zim_sign=sign))
            except Exception as exc:
                Msg.error(self, f"读取失败：{p}\n{exc}")
                self.log.append(f"[读取失败] {p}：{exc}")
        if not loaded:
            return 0

        if len(paths) > 1:
            for i, sp in enumerate(loaded, start=1):
                sp.index = i

        if not append:
            self.spectra = loaded
            self._spec_keys = _compute_spec_keys(loaded)
            self.results = [None] * len(loaded)
            self.overrides = {}
            self._auto_splits = {}
            self._last_import_sources = [str(p) for p in paths]
            self._from_eis_link = False
            self._link_source = ""
            self._pending_link_state = None
            if source_label:
                self._source_name = source_label
            elif len(paths) == 1:
                p0 = Path(paths[0])
                self._source_name = p0.name if p0.is_dir() else p0.stem
            else:
                self._source_name = Path(paths[0]).parent.name or "EIS"
            self.link_banner.hide()
            self._set_check(None, None)
        else:
            max_idx = max(
                (s.index if s.index > 0 else i for i, s in enumerate(self.spectra, start=1)),
                default=0,
            )
            if max_idx > 0:
                for i, sp in enumerate(loaded, start=1):
                    sp.index = max_idx + i
            self._ensure_spec_keys()
            counts: dict[tuple[str, str], int] = {}
            for g, n, occ in self._spec_keys:
                counts[(g, n)] = max(counts.get((g, n), 0), occ + 1)
            self.spectra.extend(loaded)
            self._spec_keys.extend(_compute_spec_keys(loaded, counts))
            self.results.extend([None] * len(loaded))
            self._set_check(None, self.drt_cmp)
            self._last_import_sources.extend(str(p) for p in paths)

        self.banner.hide()
        self._refresh_spectra_table()
        self._select_spectrum(0 if not append else len(self.spectra) - len(loaded))
        self._rebuild_trend_controls()
        self._sync_action_buttons()
        self.status.emit(f"EIS 拟合：已载入 {len(self.spectra)} 条谱")
        return len(loaded)

    def receive_link(self, info: dict) -> None:
        """接收来自“原位 EIS 分段”页送入的 DRT 输入文件夹（含 drt_manifest.json）。"""
        pending = self._pending_link_state
        drt_dir = info["drt_dir"]
        self.settings.setValue("fit/last_dir", drt_dir)
        # 联动目录已由 export_for_drt 统一为物理符号，用当前 auto 自动识别为 keep
        self._syncing_ui = True
        idx_auto = self.cb_sign.findData("auto")
        if idx_auto >= 0:
            self.cb_sign.setCurrentIndex(idx_auto)
        self._syncing_ui = False

        src_base = info.get("name") or Path(str(info.get("source", "EIS"))).stem
        count = self.load_from_paths([drt_dir], append=False, source_label=src_base)
        self._from_eis_link = True
        self._link_source = str(info.get("source", ""))
        g = info.get("by_group", {})
        extra = f"；另有 {info['skipped']} 段缺少三列数据未送入" if info.get("skipped") else ""
        self.link_banner.show_message(
            f"<b>来自原位 EIS 分段</b>：{info.get('source', '')}，共载入 {count} 条谱"
            f"（initial {g.get('initial', 0)} / charge {g.get('charge', 0)} / discharge {g.get('discharge', 0)}）{extra}。"
            "可直接点“批量拟合全部”或逐条调整。",
            "info",
            [("← 返回 EIS 分段", self.back_to_eis.emit)],
        )
        self.banner.hide()
        if isinstance(pending, dict):
            self._apply_pending_link_state(pending)

    def remove_current_spectrum(self) -> None:
        pos = self._current_pos
        if not (0 <= pos < len(self.spectra)):
            return
        self._ensure_spec_keys()
        self.spectra.pop(pos)
        self._spec_keys.pop(pos)
        self.results.pop(pos)
        kk = None if self.kk is None else self.kk[:pos] + self.kk[pos + 1:]
        # 重映射 overrides 与 auto_splits 下标
        new_ov: dict[int, dict[str, Any]] = {}
        for k, v in self.overrides.items():
            if k < pos:
                new_ov[k] = v
            elif k > pos:
                new_ov[k - 1] = v
        self.overrides = new_ov
        self._auto_splits = {}
        self._refresh_spectra_table()
        if self.spectra:
            self._select_spectrum(min(pos, len(self.spectra) - 1))
        else:
            self._select_spectrum(-1)
        self._set_check(kk, None)
        self._rebuild_trend_controls()
        self._sync_action_buttons()

    def clear_spectra(self) -> None:
        if not self.spectra and self._pending_link_state is None:
            return
        self.spectra.clear()
        self._spec_keys.clear()
        self.results.clear()
        self.overrides.clear()
        self._auto_splits.clear()
        self._last_import_sources.clear()
        self._from_eis_link = False
        self._link_source = ""
        self._pending_link_state = None
        self.link_banner.hide()
        self.banner.hide()
        self._refresh_spectra_table()
        self._select_spectrum(-1)
        self._set_check(None, None)
        self._rebuild_trend_controls()
        self._sync_action_buttons()

    def _on_sign_changed(self, *_) -> None:
        if self._syncing_ui:
            return
        self._save_settings()
        if not self.spectra:
            return
        # 若来源路径仍在磁盘上则按新符号重新读取，否则保留原列表并重置拟合
        if self._last_import_sources and all(os.path.exists(p) for p in self._last_import_sources):
            sources = list(self._last_import_sources)
            src_name = self._source_name
            self.load_from_paths(sources, append=False, source_label=src_name)
        else:
            sign = str(self.cb_sign.currentData() or "auto")
            if sign == "flip":
                for sp in self.spectra:
                    sp.z = sp.z.real - 1j * sp.z.imag
            self.results = [None] * len(self.spectra)
            self._set_check(None, None)
            self._auto_splits.clear()
            self._refresh_spectra_table()
            self._refresh_current_view()

    # 拖放支持
    def dragEnterEvent(self, e) -> None:
        if e.mimeData().hasUrls() and not self.is_running():
            for url in e.mimeData().urls():
                p = url.toLocalFile()
                if p and (os.path.isdir(p) or p.lower().endswith(_DATA_EXTS)):
                    e.acceptProposedAction()
                    return
        super().dragEnterEvent(e)

    def dropEvent(self, e) -> None:
        if self.is_running():
            return
        paths = []
        for url in e.mimeData().urls():
            p = url.toLocalFile()
            if p and (os.path.isdir(p) or p.lower().endswith(_DATA_EXTS)):
                paths.append(os.path.normpath(p))
        if paths:
            self.load_from_paths(paths, append=False)
            e.acceptProposedAction()

    # ================================================================== 电路与拟合设置联动
    def _current_template_key(self) -> str:
        return str(self.cb_template.currentData() or "auto")

    def _parse_f_range(self) -> tuple[Optional[float], Optional[float]]:
        def _one(ed: QtWidgets.QLineEdit, label: str) -> Optional[float]:
            txt = ed.text().strip()
            if not txt:
                return None
            try:
                val = float(txt)
            except ValueError:
                raise ValueError(f"{label}不是有效数字：{txt}")
            if not math.isfinite(val) or val <= 0.0:
                raise ValueError(f"{label}必须大于 0。")
            return val

        f_min = _one(self.ed_fmin, "频率下限")
        f_max = _one(self.ed_fmax, "频率上限")
        if f_min is not None and f_max is not None and f_min >= f_max:
            raise ValueError("频率下限必须小于频率上限。")
        return (f_min, f_max)

    def _safe_f_range(self) -> Optional[tuple[Optional[float], Optional[float]]]:
        try:
            fr = self._parse_f_range()
            return None if (fr[0] is None and fr[1] is None) else fr
        except ValueError:
            return None

    def _resolve_preview_circuit(self, pos: int) -> Optional[Circuit]:
        key = self._current_template_key()
        if key == "custom":
            txt = self.cb_custom_cdc.currentText().strip()
            if not txt:
                return None
            try:
                return parse_cdc(txt)
            except CDCParseError:
                return None
        if key == "auto":
            forced = self.overrides.get(pos, {}).get("circuit")
            if forced:
                return parse_cdc(TEMPLATES[forced].cdc)
            if 0 <= pos < len(self.results) and self.results[pos] is not None:
                res = self.results[pos]
                if res.template_key in ("single_wo", "double_wo", "randles_w", "double_w"):
                    return res.circuit
            ov = self.overrides.get(pos, {})
            if "splits" in ov:
                n_sp = len(ov["splits"])
                return parse_cdc(TEMPLATES["single_wo" if n_sp <= 1 else "double_wo"].cdc)
            if 0 <= pos < len(self.spectra):
                sp_auto = self._get_auto_split(pos, n_arcs=None)
                chosen = "double_wo" if len(sp_auto.peaks) >= 2 else "single_wo"
                return parse_cdc(TEMPLATES[chosen].cdc)
            return parse_cdc(TEMPLATES["single_wo"].cdc)
        return parse_cdc(TEMPLATES[key].cdc)

    def _circuit_arg_for_fit(self) -> Union[Circuit, str]:
        key = self._current_template_key()
        if key == "auto":
            return "auto"
        if key == "custom":
            txt = self.cb_custom_cdc.currentText().strip()
            circ = parse_cdc(txt)  # 不合法时抛 CDCParseError
            self._remember_custom_cdc(txt)
            return circ
        return key

    def _sync_inductor_default(self, circ: Optional[Circuit]) -> None:
        """按 Spec 4.2：电路不含 L 时默认开排除高频感抗点，含 L 时默认关。"""
        if circ is None:
            return
        has_l = circ.has_inductor
        if self._last_has_inductor is None or has_l != self._last_has_inductor:
            self._last_has_inductor = has_l
            was = self._syncing_ui
            self._syncing_ui = True
            try:
                self.sw_excl_ind.setChecked(not has_l)
            finally:
                self._syncing_ui = was

    def _on_template_changed(self, *_) -> None:
        key = self._current_template_key()
        tmpl = TEMPLATES[key]
        self.lb_tmpl_desc.setText(tmpl.description)
        is_custom = key == "custom"
        self.custom_box.setVisible(is_custom)
        self.lb_cdc.setVisible(not is_custom)

        if is_custom:
            self._on_custom_cdc_changed(self.cb_custom_cdc.currentText())
        else:
            if key == "auto":
                self.lb_cdc.setText("自动识别：单弧 R(Q(RWo)) / 双弧 R(QR)(Q(RWo))")
                self._sync_inductor_default(parse_cdc(TEMPLATES["single_wo"].cdc))
            else:
                self.lb_cdc.setText(f"CDC：{tmpl.cdc}")
                self._sync_inductor_default(parse_cdc(tmpl.cdc))

        self._auto_splits.clear()
        self._save_settings()
        self._refresh_current_view()

    def _on_custom_cdc_changed(self, text: str) -> None:
        c = theme.current()
        txt = text.strip()
        if not txt:
            self.lb_custom_status.setStyleSheet(f"color: {c['muted']};")
            self.lb_custom_status.setText("请输入等效电路 CDC，例如 R(QR) 或 R(Q(RWo))。")
            self._refresh_current_view()
            return
        try:
            circ = parse_cdc(txt)
            self.lb_custom_status.setStyleSheet(f"color: {c['success']};")
            self.lb_custom_status.setText(
                f"✓ 合法（{circ.normalized_cdc}，{circ.n_params} 个参数：{', '.join(circ.param_names)}）"
            )
            self._sync_inductor_default(circ)
        except CDCParseError as exc:
            self.lb_custom_status.setStyleSheet(f"color: {c['danger']};")
            self.lb_custom_status.setText(f"✕ {exc}")
        self._auto_splits.clear()
        self._refresh_current_view()

    def _on_fit_setting_changed(self, *_) -> None:
        if self._syncing_ui:
            return
        self._save_settings()
        self._refresh_current_plot()

    # ================================================================== 谱列表与单谱视图刷新
    def _refresh_spectra_table(self) -> None:
        c = theme.current()
        self.tbl_spectra.blockSignals(True)
        self.tbl_spectra.setRowCount(len(self.spectra))
        for pos, sp in enumerate(self.spectra):
            idx_num = sp.index if sp.index > 0 else pos + 1
            it_idx = QtWidgets.QTableWidgetItem(str(idx_num))
            it_idx.setTextAlignment(Qt.AlignCenter)

            if sp.group and sp.group.lower() in sp.name.lower():
                label = sp.group if math.isfinite(sp.voltage) else sp.name
            elif sp.group:
                label = f"{sp.group} · {sp.name}"
            else:
                label = sp.name
            if pos in self.overrides and self.overrides[pos]:
                label = "✎ " + label
            it_name = QtWidgets.QTableWidgetItem(label)
            if pos in self.overrides and self.overrides[pos]:
                it_name.setToolTip("已手动调整（分界点 / 初值 / 固定参数）")

            v_str = f"{sp.voltage:.3f}V" if math.isfinite(sp.voltage) else "—"
            it_v = QtWidgets.QTableWidgetItem(v_str)
            it_v.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)

            res = self.results[pos] if pos < len(self.results) else None
            if res is None:
                st_text, st_col = "—", c["muted"]
            elif res.status == "成功":
                st_text, st_col = "✓ 成功", c["success"]
            elif res.status == "警告":
                st_text, st_col = "⚠ 警告", c["warn"]
            else:
                st_text, st_col = "✕ 失败", c["danger"]
            it_st = QtWidgets.QTableWidgetItem(st_text)
            it_st.setTextAlignment(Qt.AlignCenter)
            it_st.setForeground(QtGui.QBrush(QtGui.QColor(st_col)))

            self.tbl_spectra.setItem(pos, 0, it_idx)
            self.tbl_spectra.setItem(pos, 1, it_name)
            self.tbl_spectra.setItem(pos, 2, it_v)
            self.tbl_spectra.setItem(pos, 3, it_st)

        if 0 <= self._current_pos < len(self.spectra):
            self.tbl_spectra.selectRow(self._current_pos)
        self.tbl_spectra.blockSignals(False)
        self.lb_spec_count.setText(f"{len(self.spectra)} 条谱")

    def _select_spectrum(self, pos: int) -> None:
        if not (0 <= pos < len(self.spectra)):
            self._current_pos = -1
            self._refresh_current_view()
            return
        self._current_pos = pos
        self.tbl_spectra.blockSignals(True)
        self.tbl_spectra.selectRow(pos)
        self.tbl_spectra.blockSignals(False)
        self._refresh_current_view()

    def _on_spectrum_row_changed(self, row: int, _col: int, _prev_r: int, _prev_c: int) -> None:
        if row != self._current_pos:
            self._current_pos = row
            self._refresh_current_view()

    def _get_auto_split(self, pos: int, n_arcs: Optional[int]) -> ArcSplit:
        key = pos
        if key not in self._auto_splits:
            self._auto_splits[key] = detect_arcs(self.spectra[pos], n_arcs=n_arcs)
        return self._auto_splits[key]

    def _current_splits_for(self, pos: int, circ: Optional[Circuit]) -> tuple[list[int], bool]:
        """返回 (分界点下标列表, 是否为手动分界)。"""
        if not (0 <= pos < len(self.spectra)):
            return [], False
        ov = self.overrides.get(pos, {})
        if "splits" in ov:
            return list(ov["splits"]), True
        res = self.results[pos] if pos < len(self.results) else None
        if res is not None and res.arc_split is not None:
            return list(res.arc_split.splits), False
        n_arcs = None if self._current_template_key() == "auto" else (len(circ.arcs) if circ else None)
        sp = self._get_auto_split(pos, n_arcs=n_arcs)
        return list(sp.splits), False

    def _refresh_current_view(self) -> None:
        pos = self._current_pos
        self.check_tab.set_current(pos)
        if not (0 <= pos < len(self.spectra)):
            self._rebuild_split_controls([], False)
            self._populate_param_table(None, {}, {}, None)
            self._update_diagnostics(None)
            self.spec_plot.set_data(None)
            self._sync_action_buttons()
            return

        spec = self.spectra[pos]
        res = self.results[pos]
        circ = self._resolve_preview_circuit(pos)
        splits, is_manual_splits = self._current_splits_for(pos, circ)

        self._rebuild_split_controls(splits, is_manual_splits)

        init_map: dict[str, float] = {}
        fixed_map: dict[str, float] = {}
        if circ is not None:
            try:
                auto_init = initial_guess(spec, circ, splits=splits if splits else None)
            except Exception:
                auto_init = {n: 1.0 for n in circ.param_names}
            init_map = dict(auto_init)
            ov = self.overrides.get(pos, {})
            for k, v in ov.get("init", {}).items():
                if k in init_map:
                    init_map[k] = float(v)
            for k, v in ov.get("fixed", {}).items():
                if k in init_map:
                    fixed_map[k] = float(v)
                    init_map[k] = float(v)

        # 若已有拟合结果且电路匹配当前预览电路，展示拟合值与误差
        show_res = res if (res is not None and circ is not None and res.circuit.normalized_cdc == circ.normalized_cdc) else None
        self._populate_param_table(circ, init_map, fixed_map, show_res)
        self._update_diagnostics(res)
        self._refresh_current_plot(splits=splits)
        self._sync_action_buttons()

    def _refresh_current_plot(self, splits: Optional[list[int]] = None) -> None:
        pos = self._current_pos
        if not (0 <= pos < len(self.spectra)):
            self.spec_plot.set_data(None)
            return
        spec = self.spectra[pos]
        res = self.results[pos]
        circ = self._resolve_preview_circuit(pos)
        if splits is None:
            splits, _ = self._current_splits_for(pos, circ)
        if res is not None and res.mask is not None and res.mask.size == spec.freq.size:
            mask = np.asarray(res.mask, dtype=bool)
        else:
            fr = self._safe_f_range()
            mask = _build_mask(spec.freq, spec.z, fr, self.sw_excl_ind.isChecked())
        self.spec_plot.set_data(spec, result=res, mask=mask, splits=splits)

    # ================================================================== 分界点控制
    def _rebuild_split_controls(self, splits: list[int], is_manual: bool) -> None:
        while self._split_bar_lay.count():
            item = self._split_bar_lay.takeAt(0)
            w = item.widget()
            if w is not None:
                w.deleteLater()
            elif item.layout() is not None:
                sub = item.layout()
                while sub.count():
                    sw = sub.takeAt(0).widget()
                    if sw is not None:
                        sw.deleteLater()
        self._split_spins = []
        self._split_freq_labels = []

        self.lb_split_mode.setText("已手动调整" if is_manual else "自动检测")
        self.bt_reset_splits.setEnabled(is_manual and not self.is_running())

        if not splits or not (0 <= self._current_pos < len(self.spectra)):
            lb = muted("当前无分界点（单弧无尾或尚未导入数据）")
            self._split_bar_lay.addWidget(lb)
            return

        freq = self.spectra[self._current_pos].freq
        n = freq.size
        for slot, s_idx in enumerate(splits):
            row = QtWidgets.QHBoxLayout()
            row.setSpacing(6)
            row.addWidget(QtWidgets.QLabel(f"分界 S{slot + 1}：点 #"))
            sp = QtWidgets.QSpinBox()
            sp.setRange(1, max(1, n - 2))
            sp.setValue(int(np.clip(s_idx, 1, max(1, n - 2))))
            sp.setFixedWidth(68)
            sp.setEnabled(not self.is_running())
            sp.valueChanged.connect(lambda val, sl=slot: self._on_split_spin_changed(sl, val))
            row.addWidget(sp)
            f_val = float(freq[int(np.clip(s_idx, 0, n - 1))])
            lb_f = muted(f"{f_val:.3g} Hz", wrap=False)
            row.addWidget(lb_f, 1)
            self._split_spins.append(sp)
            self._split_freq_labels.append(lb_f)
            self._split_bar_lay.addLayout(row)

    def _apply_manual_split(self, slot: int, new_idx: int) -> None:
        pos = self._current_pos
        if not (0 <= pos < len(self.spectra)):
            return
        circ = self._resolve_preview_circuit(pos)
        cur_splits, _ = self._current_splits_for(pos, circ)
        if not (0 <= slot < len(cur_splits)):
            return
        n = self.spectra[pos].freq.size
        lo = (cur_splits[slot - 1] + 1) if slot > 0 else 1
        hi = (cur_splits[slot + 1] - 1) if slot + 1 < len(cur_splits) else (n - 2)
        clamped = int(np.clip(new_idx, lo, max(lo, hi)))
        cur_splits[slot] = clamped

        ov = self.overrides.setdefault(pos, {})
        ov["splits"] = list(cur_splits)
        # 拖完 / 改完分界后自动重新估初值（已固定参数不动）
        self.reguess_current(keep_fixed=True, refresh_all=True)

    def _on_split_spin_changed(self, slot: int, val: int) -> None:
        if self._syncing_ui:
            return
        self._apply_manual_split(slot, int(val))

    def _on_plot_split_dragging(self, slot: int, new_idx: int) -> None:
        if 0 <= slot < len(self._split_spins) and 0 <= self._current_pos < len(self.spectra):
            sp = self._split_spins[slot]
            sp.blockSignals(True)
            sp.setValue(new_idx)
            sp.blockSignals(False)
            freq = self.spectra[self._current_pos].freq
            if 0 <= new_idx < freq.size:
                self._split_freq_labels[slot].setText(f"{freq[new_idx]:.3g} Hz")

    def _on_plot_split_changed(self, slot: int, new_idx: int) -> None:
        if self.is_running():
            return
        self._apply_manual_split(slot, int(new_idx))

    def reset_current_splits(self) -> None:
        pos = self._current_pos
        if not (0 <= pos < len(self.spectra)):
            return
        ov = self.overrides.get(pos)
        if ov and "splits" in ov:
            del ov["splits"]
            if not ov:
                self.overrides.pop(pos, None)
        self._auto_splits.pop(pos, None)
        self.reguess_current(keep_fixed=True, refresh_all=True)

    # ================================================================== 参数表操作
    def _aliases_for_circuit(self, circ: Circuit, res: Optional[FitResult]) -> dict[str, str]:
        if res is not None and res.aliases:
            return dict(res.aliases)
        if res is not None and res.template_key in TEMPLATES:
            return dict(TEMPLATES[res.template_key].aliases)
        key = self._current_template_key()
        if key in TEMPLATES and TEMPLATES[key].cdc == circ.normalized_cdc:
            return dict(TEMPLATES[key].aliases)
        for tmpl in TEMPLATES.values():
            if tmpl.cdc and tmpl.cdc == circ.normalized_cdc:
                return dict(tmpl.aliases)
        return {}

    def _populate_param_table(
        self,
        circ: Optional[Circuit],
        init_map: dict[str, float],
        fixed_map: dict[str, float],
        res: Optional[FitResult],
    ) -> None:
        was = self._syncing_ui
        self._syncing_ui = True
        self.tbl_params.blockSignals(True)
        try:
            if circ is None:
                self.tbl_params.setRowCount(0)
                return
            aliases = self._aliases_for_circuit(circ, res)
            self.tbl_params.setRowCount(circ.n_params)
            for row_i, (pname, unit) in enumerate(zip(circ.param_names, circ.units)):
                alias = aliases.get(pname)
                disp = f"{pname} ({alias})" if alias else pname
                it_name = QtWidgets.QTableWidgetItem(disp)
                it_name.setData(Qt.UserRole, pname)
                it_name.setFlags(it_name.flags() & ~Qt.ItemIsEditable)

                iv = init_map.get(pname, float("nan"))
                it_init = QtWidgets.QTableWidgetItem(_fmt_val(iv))
                it_init.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)

                it_fix = QtWidgets.QTableWidgetItem("")
                it_fix.setFlags((it_fix.flags() & ~Qt.ItemIsEditable) | Qt.ItemIsUserCheckable)
                it_fix.setCheckState(Qt.Checked if pname in fixed_map else Qt.Unchecked)
                it_fix.setTextAlignment(Qt.AlignCenter)

                if res is not None and res.status != "失败" and pname in res.params:
                    fit_str = _fmt_val(res.params[pname])
                    if pname in res.fixed:
                        err_str = "固定"
                    else:
                        ep = res.stderr_pct.get(pname, float("nan"))
                        err_str = f"{ep:.1f}%" if math.isfinite(ep) else "—"
                else:
                    fit_str, err_str = "—", "—"

                it_fit = QtWidgets.QTableWidgetItem(fit_str)
                it_fit.setFlags(it_fit.flags() & ~Qt.ItemIsEditable)
                it_fit.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)

                it_err = QtWidgets.QTableWidgetItem(err_str)
                it_err.setFlags(it_err.flags() & ~Qt.ItemIsEditable)
                it_err.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)

                it_unit = QtWidgets.QTableWidgetItem(unit)
                it_unit.setFlags(it_unit.flags() & ~Qt.ItemIsEditable)

                self.tbl_params.setItem(row_i, 0, it_name)
                self.tbl_params.setItem(row_i, 1, it_init)
                self.tbl_params.setItem(row_i, 2, it_fix)
                self.tbl_params.setItem(row_i, 3, it_fit)
                self.tbl_params.setItem(row_i, 4, it_err)
                self.tbl_params.setItem(row_i, 5, it_unit)
        finally:
            self.tbl_params.blockSignals(False)
            self._syncing_ui = was

    def _bind_circuit(self, pos: int, pname: str = "") -> None:
        """
        自动选电路时，手动改的参数按表里显示的那个电路理解。R2 在单弧里是 Rct，在双弧里是 Rsei：
        表里显示的不是单弧时，这条谱以后就固定用显示的电路，免得改的是 Rsei、拟合时却当成 Rct。
        （显示单弧时不用固定，fit_spectrum 会把单弧的名字换成双弧里同一含义的参数；R1 在哪个电路里都是 Rs。）
        """
        if self._current_template_key() != "auto" or pname == "R1" or self.overrides.get(pos, {}).get("circuit"):
            return
        circ = self._resolve_preview_circuit(pos)
        key = next((k for k in _AUTO_RESULT_KEYS if circ is not None and TEMPLATES[k].cdc == circ.normalized_cdc), "")
        if key and key != "single_wo":
            self.overrides.setdefault(pos, {})["circuit"] = key
            self.log.append(f"{self.spectra[pos].name}：手动改了参数，这条谱固定用 {TEMPLATES[key].cdc} 拟合，不再自动选电路。")

    def _trim_override(self, pos: int) -> None:
        ov = self.overrides.get(pos)
        if ov is not None and not ov.get("init") and not ov.get("fixed"):
            ov.pop("circuit", None)
        if not ov:
            self.overrides.pop(pos, None)

    def _overrides_for_fit(self) -> dict[int, dict[str, Any]]:
        """送去拟合的手动设置（副本）；选了具体电路时，自动模式下记的电路不用。"""
        auto = self._current_template_key() == "auto"
        return {pos: {k: (dict(v) if isinstance(v, dict) else list(v) if isinstance(v, (list, tuple)) else v)
                      for k, v in ov.items() if auto or k != "circuit"}
                for pos, ov in self.overrides.items()}

    def _on_param_item_changed(self, item: QtWidgets.QTableWidgetItem) -> None:
        if self._syncing_ui:
            return
        pos = self._current_pos
        if not (0 <= pos < len(self.spectra)):
            return
        row = item.row()
        col = item.column()
        name_item = self.tbl_params.item(row, 0)
        if name_item is None:
            return
        pname = str(name_item.data(Qt.UserRole) or "")
        if not pname:
            return

        if col == 1:
            txt = item.text().strip()
            try:
                val = float(txt)
                if not math.isfinite(val):
                    raise ValueError
            except ValueError:
                return
            self._bind_circuit(pos, pname)
            ov = self.overrides.setdefault(pos, {})
            ov.setdefault("init", {})[pname] = val
            fix_item = self.tbl_params.item(row, 2)
            if fix_item is not None and fix_item.checkState() == Qt.Checked:
                ov.setdefault("fixed", {})[pname] = val
            self._refresh_spectra_table()

        elif col == 2:
            checked = item.checkState() == Qt.Checked
            if checked:
                self._bind_circuit(pos, pname)
            ov = self.overrides.setdefault(pos, {})
            if checked:
                init_item = self.tbl_params.item(row, 1)
                try:
                    val = float(init_item.text().strip()) if init_item else 1.0
                except ValueError:
                    val = 1.0
                ov.setdefault("fixed", {})[pname] = val
            else:
                if "fixed" in ov:
                    ov["fixed"].pop(pname, None)
                    if not ov["fixed"]:
                        ov.pop("fixed", None)
                self._trim_override(pos)
            self._refresh_spectra_table()

    def reguess_current(self, *, keep_fixed: bool = True, refresh_all: bool = True) -> None:
        """按当前分界点重新估计当前谱初值；keep_fixed=True 时保持已固定参数不变。"""
        pos = self._current_pos
        if not (0 <= pos < len(self.spectra)):
            return
        circ = self._resolve_preview_circuit(pos)
        if circ is None:
            return
        splits, _ = self._current_splits_for(pos, circ)
        spec = self.spectra[pos]
        try:
            guessed = initial_guess(spec, circ, splits=splits if splits else None)
        except Exception as exc:
            self.log.append(f"[估初值失败] {exc}")
            return

        ov = self.overrides.get(pos, {})
        fixed = dict(ov.get("fixed", {})) if keep_fixed else {}
        if "init" in ov:
            # 清除非固定参数的旧手动初值，使新估初值生效
            if fixed:
                ov["init"] = {k: v for k, v in fixed.items()}
            else:
                ov.pop("init", None)
        self._trim_override(pos)

        if refresh_all:
            self._refresh_spectra_table()
            self._refresh_current_view()
        else:
            init_map = dict(guessed)
            init_map.update(fixed)
            self._populate_param_table(circ, init_map, fixed, None)

    def use_fit_as_init(self) -> None:
        """把当前谱的拟合值填入初值列。"""
        pos = self._current_pos
        if not (0 <= pos < len(self.spectra)):
            return
        res = self.results[pos]
        if res is None or res.status == "失败":
            return Msg.warn(self, "当前谱尚未拟合成功，无法将拟合值设为初值。")
        self._bind_circuit(pos)
        ov = self.overrides.setdefault(pos, {})
        ov["init"] = {k: float(v) for k, v in res.params.items() if math.isfinite(v)}
        for k in list(ov.get("fixed", {}).keys()):
            if k in ov["init"]:
                ov["fixed"][k] = ov["init"][k]
        self._refresh_spectra_table()
        self._refresh_current_view()

    # ================================================================== 诊断区（855c360）
    def _update_diagnostics(self, res: Optional[FitResult]) -> None:
        c = theme.current()
        is_auto = self._current_template_key() == "auto"

        if is_auto:
            if res is not None and res.template_key in ("single_wo", "double_wo", "randles_w", "double_w"):
                arc_labels = {
                    "single_wo": "单弧",
                    "double_wo": "双弧",
                    "randles_w": "单弧 + Warburg",
                    "double_w": "双弧 + Warburg",
                }
                arc_txt = arc_labels[res.template_key]
                self.lb_auto_choice.setText(f"自动识别：已选用{arc_txt} {res.circuit.normalized_cdc}")
                self.lb_auto_choice.setStyleSheet(f"color: {c['accent']}; font-weight: 600; font-size: 9pt;")
                self.lb_cdc.setText(f"自动识别：已选用{arc_txt} {res.circuit.normalized_cdc}")
            else:
                self.lb_auto_choice.setText("自动识别：拟合时将比较单弧 / 双弧 AICc 自动择优")
                self.lb_auto_choice.setStyleSheet(f"color: {c['muted']}; font-size: 9pt;")
                self.lb_cdc.setText("自动识别：单弧 R(Q(RWo)) / 双弧 R(QR)(Q(RWo))")
            self.lb_auto_choice.show()
        else:
            self.lb_auto_choice.hide()

        if res is None:
            self.lb_fit_summary.hide()
            self.lb_warnings.hide()
            self.lb_notes.hide()
            return

        rms_txt = f"{res.rms_pct:.2f}%" if math.isfinite(res.rms_pct) else "—"
        chi_txt = f"{res.chi2:.3g}" if math.isfinite(res.chi2) else "—"
        self.lb_fit_summary.setText(
            f"状态：{res.status} · 均方根残差：{rms_txt} · χ² = {chi_txt} · 拟合点 {res.n_used}/{res.mask.size}"
        )
        self.lb_fit_summary.show()

        if res.warnings:
            col = c["danger"] if res.status == "失败" else c["warn"]
            self.lb_warnings.setStyleSheet(f"color: {col}; font-size: 9pt;")
            self.lb_warnings.setText("\n".join(f"⚠ {w}" for w in res.warnings))
            self.lb_warnings.show()
        else:
            self.lb_warnings.hide()

        if res.notes:
            self.lb_notes.setStyleSheet(f"color: {c['muted']}; font-size: 8.8pt;")
            self.lb_notes.setText("\n".join(f"• {n}" for n in res.notes))
            self.lb_notes.show()
        else:
            self.lb_notes.hide()

    # ================================================================== 趋势页
    def _rebuild_trend_controls(self) -> None:
        prev_checked = {k: ck.isChecked() for k, ck in self._trend_checks.items()}
        while self._trend_checks_lay.count():
            w = self._trend_checks_lay.takeAt(0).widget()
            if w is not None:
                w.deleteLater()
        self._trend_checks = {}

        # 收集可用参数（优先主要电阻别名，再附加其余常见参数）
        aliases: list[str] = []
        named: list[str] = []
        raws: list[str] = []
        for r in self.results:
            if r is None or r.status == "失败":
                continue
            amap = self._aliases_for_circuit(r.circuit, r)
            for a in _ALIAS_ORDER:
                if a in amap.values() and a not in aliases:
                    aliases.append(a)
            for dname in r.derived:                      # C_eff_ct、f_c_sei 这类按含义命名的，单弧双弧混着也能比
                if re.fullmatch(r"(C_eff|f_c)_\w+", dname) and dname not in named:
                    named.append(dname)
            for pname in [*r.circuit.param_names, *r.derived]:
                if pname not in raws and pname not in amap:          # 有别名的电阻上面已经列了
                    raws.append(pname)
        circuits = {r.circuit.normalized_cdc for r in self.results if r is not None and r.status != "失败"}
        if len(circuits) > 1:
            # 有的谱用单弧、有的用双弧：带编号的参数在两种电路里含义不同，连成一条线没有意义
            raws = [p for p in raws if not re.match(r"(R|CPE|C_eff|f_c)\d", p)]
        elif named:
            raws = [p for p in raws if not re.fullmatch(r"(C_eff|f_c)\d+", p)]
        named.sort(key=lambda n: (not n.startswith("C_eff"), n))

        choices = aliases + named + [p for p in raws if p not in aliases and p not in named][:8]
        default_on = set(aliases) if aliases else set(choices[:3])

        for name in choices:
            ck = QtWidgets.QCheckBox(name)
            ck.setChecked(prev_checked.get(name, name in default_on))
            ck.toggled.connect(self._redraw_trend)
            self._trend_checks[name] = ck
            self._trend_checks_lay.addWidget(ck)

        self._redraw_trend()

    def _redraw_trend(self, *_) -> None:
        sel = [name for name, ck in self._trend_checks.items() if ck.isChecked()]
        self.trend_plot.set_data(self.spectra, self.results, sel)

    def _on_trend_point_clicked(self, pos: int) -> None:
        if 0 <= pos < len(self.spectra):
            self._select_spectrum(pos)
            self.tabs.setCurrentIndex(0)

    # ================================================================== 拟合与导出（FuncWorker）
    def is_running(self) -> bool:
        return bool(self.worker and self.worker.isRunning())

    def stop_and_wait(self) -> None:
        if self.is_running() and self.worker is not None:
            self.worker.stop()
            self.worker.wait(30000)

    def _sync_action_buttons(self) -> None:
        has_data = len(self.spectra) > 0
        has_sel = 0 <= self._current_pos < len(self.spectra)
        has_any_result = any(r is not None for r in self.results)
        cur_res = self.results[self._current_pos] if has_sel else None
        busy = self.is_running()

        self.bt_del_spec.setEnabled(has_sel and not busy)
        self.bt_clear_spec.setEnabled(has_data and not busy)
        self.bt_reguess.setEnabled(has_sel and not busy)
        self.bt_use_fit.setEnabled(has_sel and cur_res is not None and cur_res.status != "失败" and not busy)
        self.bt_fit_one.setEnabled(has_sel and not busy)
        self.bt_export.setEnabled(has_any_result and not busy)
        self.bt_to_arr.setEnabled(has_any_result and not busy)
        self.check_tab.bt_kk.setEnabled(has_data and not busy)
        self.check_tab.bt_drt.setEnabled(has_any_result and not busy)

        if busy and self._worker_mode in ("batch", "check"):
            self.bt_fit_batch.setEnabled(True)
            self.bt_fit_batch.setText("停止")
            set_kind(self.bt_fit_batch, "danger")
        else:
            self.bt_fit_batch.setEnabled(has_data and not busy)
            self.bt_fit_batch.setText("批量拟合全部")
            set_kind(self.bt_fit_batch, "accent-outline")

    def _set_controls_enabled(self, on: bool) -> None:
        for w in self._lock_widgets:
            w.setEnabled(on)
        for sp in self._split_spins:
            sp.setEnabled(on)
        if on:
            self._sync_action_buttons()

    def _start_worker(self, job, on_done, mode: str, status_msg: str) -> None:
        self._worker_mode = mode
        self.banner.hide()
        self.pbar.setRange(0, 0 if mode not in ("batch", "check") else max(len(self.spectra), 1))
        self.pbar.setValue(0)
        self.lb_prog.setText("")
        self._set_controls_enabled(False)
        self._sync_action_buttons()
        self.status.emit(status_msg)

        self.worker = FuncWorker(job, self, quiet_errors=(ValueError, CDCParseError, FileNotFoundError))
        self.worker.log.connect(self.log.append)
        self.worker.progress.connect(self._on_progress)
        self.worker.done.connect(on_done)
        self.worker.error.connect(self._on_worker_error)
        self.worker.finished.connect(self._on_worker_finished)
        self.worker.start()

    def _on_progress(self, done: int, total: int) -> None:
        self.pbar.setRange(0, max(total, 1))
        self.pbar.setValue(done)
        self.lb_prog.setText(f"{done} / {total}")
        label = {"check": "核对", "load": "读取数据"}.get(self._worker_mode, "批量拟合")
        self.status.emit(f"EIS 拟合：{label} {done} / {total}")

    def _on_worker_error(self, msg: str) -> None:
        self.pbar.setRange(0, 1)
        self.pbar.setValue(0)
        self.status.emit("EIS 拟合：出错")
        self.notify.emit("EIS 拟合未完成", msg, False)
        self.banner.show_message(f"<b>操作未完成</b>：{msg}", "error")

    def _on_worker_finished(self) -> None:
        self._worker_mode = ""
        if self.pbar.maximum() == 0:
            self.pbar.setRange(0, 1)
        self._set_controls_enabled(True)
        self._sync_action_buttons()

    def fit_current(self) -> None:
        """在后台线程中拟合当前选中的单条谱。"""
        if self.is_running():
            return
        pos = self._current_pos
        if not (0 <= pos < len(self.spectra)):
            return Msg.warn(self, "请先导入并选中一条阻抗谱。")
        try:
            f_range = self._parse_f_range()
            circ_arg = self._circuit_arg_for_fit()
        except ValueError as exc:
            return Msg.warn(self, str(exc))

        self._save_settings()
        spec = self.spectra[pos]
        weighting = str(self.cb_weight.currentData() or "modulus")
        excl = self.sw_excl_ind.isChecked()
        ov = self._overrides_for_fit().get(pos, {})
        circ_arg = ov.get("circuit", circ_arg)
        init_ov = dict(ov["init"]) if "init" in ov else None
        fixed_ov = dict(ov["fixed"]) if "fixed" in ov else None
        splits_ov = list(ov["splits"]) if "splits" in ov else None
        fr_arg = None if (f_range[0] is None and f_range[1] is None) else f_range

        def job(log, progress, should_stop):
            log(f"开始拟合：{spec.name} | 权重={weighting}")
            res = fit_spectrum(
                spec,
                circ_arg,
                init=init_ov,
                fixed=fixed_ov,
                weighting=weighting,
                f_range=fr_arg,
                exclude_inductive=excl,
                splits=splits_ov,
            )
            log(
                f"完成：{spec.name} | {res.circuit.normalized_cdc} | {res.status} | "
                f"RMS={res.rms_pct:.2f}% | χ²={res.chi2:.3g}"
            )
            return (pos, res)

        self._start_worker(job, self._on_single_done, "single", f"EIS 拟合：正在拟合 {spec.name}…")

    def _on_single_done(self, payload: tuple[int, FitResult]) -> None:
        pos, res = payload
        self.pbar.setRange(0, 1)
        self.pbar.setValue(1)
        if 0 <= pos < len(self.results):
            self.results[pos] = res
        self._set_check(self.kk, None)
        self._refresh_spectra_table()
        if pos == self._current_pos:
            self._refresh_current_view()
        self._rebuild_trend_controls()
        rms_s = f"RMS {res.rms_pct:.2f}%" if math.isfinite(res.rms_pct) else ""
        self.status.emit(f"EIS 拟合：{self.spectra[pos].name} — {res.status} {rms_s}".strip())

    def fit_batch_or_stop(self) -> None:
        """启动全部谱批量拟合；运行中点击则停止。"""
        if self.is_running():
            if self._worker_mode in ("batch", "check") and self.worker is not None:
                self.worker.stop()
                self.bt_fit_batch.setEnabled(False)
                self.bt_fit_batch.setText("正在停止…")
            return
        if not self.spectra:
            return Msg.warn(self, "请先导入阻抗谱数据。")
        try:
            f_range = self._parse_f_range()
            circ_arg = self._circuit_arg_for_fit()
        except ValueError as exc:
            return Msg.warn(self, str(exc))

        self._save_settings()
        # 启动新一轮批量前先清掉旧结果，避免中途停止或出错时留下上一轮的结果
        self.results = [None] * len(self.spectra)
        self._set_check(self.kk, None)
        self._refresh_spectra_table()
        self._refresh_current_view()
        self._rebuild_trend_controls()

        spectra_snap = list(self.spectra)
        ov_snap = self._overrides_for_fit()
        fr_arg = None if (f_range[0] is None and f_range[1] is None) else f_range
        settings_obj = FitSettings(
            weighting=str(self.cb_weight.currentData() or "modulus"),
            f_range=fr_arg,
            exclude_inductive=self.sw_excl_ind.isChecked(),
            zim_sign=str(self.cb_sign.currentData() or "auto"),
            circuit_label=self.cb_template.currentText(),
        )

        def job(log, progress, should_stop):
            log(f"开始批量拟合：共 {len(spectra_snap)} 条谱 | 电路={settings_obj.circuit_label}")
            res_list = run_batch(
                spectra_snap,
                circ_arg,
                settings=settings_obj,
                overrides=ov_snap,
                log=log,
                progress=progress,
                should_stop=should_stop,
            )
            return res_list

        self._start_worker(job, self._on_batch_done, "batch", "EIS 拟合：批量拟合中…")

    def _on_batch_done(self, res_list: list[FitResult]) -> None:
        for i, res in enumerate(res_list):
            if i < len(self.results):
                self.results[i] = res
        n_done = len(res_list)
        n_total = len(self.spectra)
        n_ok = sum(1 for r in res_list if r.status == "成功")
        n_warn = sum(1 for r in res_list if r.status == "警告")
        n_fail = sum(1 for r in res_list if r.status == "失败")

        self._refresh_spectra_table()
        self._refresh_current_view()
        self._rebuild_trend_controls()

        if n_done < n_total:
            n_left = n_total - n_done
            msg = f"已中途停止。完成 {n_done}/{n_total} 条（成功 {n_ok} / 警告 {n_warn} / 失败 {n_fail}），其余 {n_left} 条没有拟合"
            self.status.emit("EIS 拟合：" + msg)
            self.notify.emit("EIS 批量拟合已停止", msg, False)
            self.banner.show_message(f"<b>批量拟合已停止</b>：{msg}。", "warn")
        else:
            msg = f"完成 {n_done}/{n_total} 条（成功 {n_ok} / 警告 {n_warn} / 失败 {n_fail}）"
            self.status.emit("EIS 拟合：" + msg)
            self.notify.emit("EIS 批量拟合完成", msg, n_fail == 0)
            self.banner.show_message(f"<b>批量拟合完成</b>：{msg}。", "success" if n_fail == 0 else "warn")

    # ================================================================== 核对：KK 检验、和 DRT 对照
    def _set_check(self, kk, drt_cmp) -> None:
        """更新核对结果。谱变了两项都作废，只有拟合结果变了时 KK 仍然有效。"""
        self.kk, self.drt_cmp = kk, drt_cmp
        self.check_tab.set_data(self.spectra, kk, drt_cmp, self._current_pos)

    def run_kk(self) -> None:
        if self.is_running() or not self.spectra:
            return
        spectra = list(self.spectra)

        def job(log, progress, should_stop):
            from ...core.eis_check import check_spectra
            return check_spectra(spectra, log=log, progress=progress, should_stop=should_stop)

        self._start_worker(job, self._on_kk_done, "check", "EIS 拟合：正在检查数据…")

    def _on_kk_done(self, res: list) -> None:
        self._set_check(res, self.drt_cmp)
        n = sum(1 for r in res if r is not None and not isinstance(r, str) and r.level != "未发现问题")
        self.status.emit(f"EIS 拟合：KK 检验完成，{n} 条谱需要注意" if n else "EIS 拟合：KK 检验完成，未发现问题")

    def run_drt_compare(self) -> None:
        if self.is_running():
            return
        if not any(r is not None and r.status != "失败" for r in self.results):
            return Msg.warn(self, "请先拟合，再和 DRT 对照。")
        spectra, results = list(self.spectra), list(self.results)

        def job(log, progress, should_stop):
            from ...core.eis_crosscheck import compare_with_drt
            return compare_with_drt(spectra, results, log=log, progress=progress, should_stop=should_stop)

        self._start_worker(job, self._on_drt_compare_done, "check", "EIS 拟合：正在算 DRT 并对照…")

    def _on_drt_compare_done(self, cmp) -> None:
        self._set_check(self.kk, cmp)
        self.pbar.setValue(self.pbar.maximum())
        self.status.emit(f"EIS 拟合：已和 DRT 对照 {len(cmp.tables)} 条谱")

    def send_arrhenius(self) -> None:
        """把拟合成功的弧电阻送到“活化能”页；温度从谱名、分组名或来源文件名里认。"""
        from ...core.arrhenius import temperature_from_name
        rows = [(s, r) for s, r in zip(self.spectra, self.results) if r is not None and r.status != "失败"]
        if not rows:
            return Msg.warn(self, "请先拟合。")
        names: list[str] = []
        for _, r in rows:
            for arc in r.circuit.arcs:
                n = r.aliases.get(arc.resistor.param_names[0], arc.resistor.param_names[0])
                if n not in names:
                    names.append(n)
        names.sort(key=lambda n: _ALIAS_ORDER.index(n) if n in _ALIAS_ORDER else 99)
        value = lambda r, n: next((r.params[p] for p in r.circuit.param_names
                                   if p in r.params and r.aliases.get(p, p) == n), None)
        temps = []
        for s, _ in rows:
            t = temperature_from_name(s.name)
            temps.append(temperature_from_name(s.group) if t is None and s.group else t)
        self.send_to_arrhenius.emit(dict(
            temps=temps, names=[s.name for s, _ in rows],
            columns={n: [value(r, n) for _, r in rows] for n in names},
        ))

    def _result_matches_current_settings(self, res: FitResult) -> bool:
        """判断单条拟合结果的电路模板、权重、频率范围和排除感抗点是否与当前界面一致。"""
        cur_key = self._current_template_key()
        if cur_key == "auto":
            if res.template_key not in _AUTO_RESULT_KEYS:
                return False
        elif cur_key == "custom":
            txt = self.cb_custom_cdc.currentText().strip()
            try:
                cur_cdc = parse_cdc(txt).normalized_cdc
            except CDCParseError:
                return False
            if res.circuit.normalized_cdc != cur_cdc:
                return False
        else:
            tmpl = TEMPLATES.get(cur_key)
            if res.template_key != cur_key and not (
                not res.template_key and tmpl is not None and tmpl.cdc == res.circuit.normalized_cdc
            ):
                return False

        cur_weighting = str(self.cb_weight.currentData() or "modulus")
        if res.weighting != cur_weighting:
            return False

        cur_fr = self._safe_f_range()
        if res.f_range is not None or res.exclude_inductive is not None:
            if not _same_f_range(res.f_range, cur_fr):
                return False

        if res.exclude_inductive is not None:
            if bool(res.exclude_inductive) != self.sw_excl_ind.isChecked():
                return False

        return True

    def count_setting_mismatches(self, results: Optional[Sequence[Optional[FitResult]]] = None) -> int:
        """统计有多少条结果是用和当前界面不同的设置拟合的。"""
        items = self.results if results is None else results
        return sum(1 for r in items if r is not None and not self._result_matches_current_settings(r))

    def export_zip(self, out_path: Optional[Union[str, Path]] = None) -> None:
        """导出已完成拟合的结果为 ZIP（含参数汇总、曲线、图与可选 Origin 脚本）。"""
        if self.is_running():
            return
        pairs = [(sp, r) for sp, r in zip(self.spectra, self.results) if r is not None]
        if not pairs:
            return Msg.warn(self, "尚未完成任何谱的拟合，无法导出。")

        if out_path is None:
            start_dir = self.settings.value("fit/last_dir", "") or os.path.expanduser("~")
            default_name = f"{self._source_name}_EIS拟合.zip"
            chosen, _ = QtWidgets.QFileDialog.getSaveFileName(
                self,
                "导出 EIS 拟合结果",
                os.path.join(start_dir, default_name),
                "ZIP 压缩包 (*.zip)",
            )
            if not chosen:
                return
            if not chosen.lower().endswith(".zip"):
                chosen += ".zip"
            target = Path(chosen)
            self.settings.setValue("fit/last_dir", str(target.parent))
        else:
            target = Path(out_path)

        self._save_settings()
        fr = self._safe_f_range()
        settings_obj = FitSettings(
            weighting=str(self.cb_weight.currentData() or "modulus"),
            f_range=fr,
            exclude_inductive=self.sw_excl_ind.isChecked(),
            zim_sign=str(self.cb_sign.currentData() or "auto"),
            circuit_label=(
                self.cb_custom_cdc.currentText().strip()
                if self._current_template_key() == "custom"
                else self.cb_template.currentText()
            ),
        )
        want_origin = self.sw_origin.isChecked()
        spectra_out = [sp for sp, _ in pairs]
        results_out = [r for _, r in pairs]
        self._export_mismatches = self.count_setting_mismatches(results_out)
        src_name = self._source_name
        check = None
        if self.kk is not None or self.drt_cmp is not None:
            check = dict(spectra=list(self.spectra), kk=self.kk, cmp=self.drt_cmp)

        def job(log, progress, should_stop):
            p = export_results(
                spectra_out,
                results_out,
                target,
                settings=settings_obj,
                origin=want_origin,
                log=log,
                source_name=src_name,
                check=check,
            )
            return str(p)

        self._start_worker(job, self._on_export_done, "export", "EIS 拟合：正在导出 ZIP…")

    def _on_export_done(self, zip_path: str) -> None:
        self.last_zip = zip_path
        self.pbar.setRange(0, 1)
        self.pbar.setValue(1)
        n_mismatch = self._export_mismatches
        extra = (
            f"有 {n_mismatch} 条结果是用和当前界面不同的设置拟合的，“设置”表按拟合时实际用的设置写。"
            if n_mismatch > 0
            else ""
        )
        self.status.emit(f"EIS 拟合：已导出 {os.path.basename(zip_path)}")
        self.notify.emit(
            "EIS 拟合导出完成",
            f"结果已保存到 {os.path.basename(zip_path)}" + (f"（{extra}）" if extra else ""),
            True,
        )
        self.banner.show_message(
            f"<b>导出完成</b>：结果已保存到 {zip_path}" + (f"<br>{extra}" if extra else ""),
            "success" if n_mismatch == 0 else "warn",
            [("打开所在文件夹", lambda: reveal_in_explorer(zip_path))],
        )

    # ================================================================== 主题切换
    def theme_changed(self) -> None:
        self.spec_plot.redraw()
        self.trend_plot.redraw()
        self.check_tab.theme_changed()
        self._refresh_spectra_table()
        if 0 <= self._current_pos < len(self.results):
            self._update_diagnostics(self.results[self._current_pos])
        if self._current_template_key() == "custom":
            self._on_custom_cdc_changed(self.cb_custom_cdc.currentText())

    # ================================================================== 工程保存 / 恢复
    def _ensure_spec_keys(self) -> None:
        if len(self._spec_keys) != len(self.spectra):
            self._spec_keys = _compute_spec_keys(self.spectra)

    @staticmethod
    def _parse_spec_key(raw) -> Optional[tuple[str, str, int]]:
        if not isinstance(raw, (list, tuple)) or len(raw) != 3:
            return None
        g, n, occ = raw
        if not isinstance(g, str) or not isinstance(n, str) or isinstance(occ, bool) or not isinstance(occ, int) or occ < 0:
            return None
        return (g, n, occ)

    @staticmethod
    def _sanitize_override_for_spec(ov_raw: dict, n_points: int) -> tuple[dict[str, Any], list[str]]:
        out: dict[str, Any] = {}
        warns: list[str] = []
        if "splits" in ov_raw and ov_raw["splits"] is not None:
            raw_sp = ov_raw["splits"]
            if isinstance(raw_sp, list) and all(isinstance(x, int) and not isinstance(x, bool) for x in raw_sp):
                valid_sp = [x for x in raw_sp if 1 <= x <= max(1, n_points - 2)]
                if len(valid_sp) == len(raw_sp) and valid_sp == sorted(set(valid_sp)):
                    out["splits"] = valid_sp
                else:
                    warns.append("分界点超出范围，已忽略")
            else:
                warns.append("分界点格式无效，已忽略")
        for field_name, label in (("init", "手动初值"), ("fixed", "固定参数")):
            if field_name in ov_raw and ov_raw[field_name] is not None:
                d_raw = ov_raw[field_name]
                if isinstance(d_raw, dict):
                    cleaned = {}
                    for k, v in d_raw.items():
                        if isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(float(v)):
                            cleaned[str(k)] = float(v)
                        else:
                            warns.append(f"{label} {k} 无效，已忽略")
                    if cleaned:
                        out[field_name] = cleaned
                else:
                    warns.append(f"{label}格式无效，已忽略")
        if ov_raw.get("circuit") in _AUTO_RESULT_KEYS and ("init" in out or "fixed" in out):
            out["circuit"] = ov_raw["circuit"]
        return out, warns

    def _apply_pending_link_state(self, pending: dict) -> None:
        """重新从原位 EIS 分段页送入后，按谱的 (分组, 名称) 恢复之前留住的手动设置。"""
        self._ensure_spec_keys()
        exact_map = {k: i for i, k in enumerate(self._spec_keys)}
        pair_map: dict[tuple[str, str], list[int]] = {}
        for i, (g, n, _) in enumerate(self._spec_keys):
            pair_map.setdefault((g, n), []).append(i)

        matched = 0
        unmatched: list[str] = []
        for rec in pending.get("overrides") or []:
            if not isinstance(rec, dict):
                continue
            key = self._parse_spec_key(rec.get("key"))
            if key is None:
                continue
            pos = exact_map.get(key)
            if pos is None:
                cands = pair_map.get((key[0], key[1]), [])
                if len(cands) == 1:
                    pos = cands[0]
            if pos is None:
                label = f"{key[0]}/{key[1]}" if key[0] else key[1]
                unmatched.append(label)
                continue
            ov, _ = self._sanitize_override_for_spec(rec, self.spectra[pos].freq.size)
            if ov:
                self.overrides[pos] = ov
                matched += 1

        cur_key = self._parse_spec_key(pending.get("current"))
        if cur_key is not None and cur_key in exact_map:
            self._current_pos = exact_map[cur_key]

        self._refresh_spectra_table()
        self._select_spectrum(self._current_pos if 0 <= self._current_pos < len(self.spectra) else (0 if self.spectra else -1))
        if matched or unmatched:
            parts = []
            if matched:
                parts.append(f"已按谱名和分组恢复 {matched} 条谱的手动设置")
            if unmatched:
                parts.append(f"以下谱未能对上：{'、'.join(unmatched)}")
            msg = "；".join(parts) + "。"
            self.log.append(f"[工程] {msg}")
            self.banner.show_message(msg, "warn" if unmatched else "info")

    def project_state(self, ref) -> Optional[dict[str, Any]]:
        if not self.spectra and self._pending_link_state is None:
            return None
        sources = [ref(p) for p in self._last_import_sources if p]
        if self.spectra:
            self._ensure_spec_keys()
            kept = [list(k) for k in self._spec_keys]
            ov_list = []
            for pos in sorted(self.overrides):
                ov = self.overrides[pos]
                if not ov or not (0 <= pos < len(self._spec_keys)):
                    continue
                rec: dict[str, Any] = {"key": list(self._spec_keys[pos])}
                if "splits" in ov:
                    rec["splits"] = [int(x) for x in ov["splits"]]
                if "init" in ov:
                    rec["init"] = {str(k): float(v) for k, v in ov["init"].items()}
                if "fixed" in ov:
                    rec["fixed"] = {str(k): float(v) for k, v in ov["fixed"].items()}
                if "circuit" in ov:
                    rec["circuit"] = str(ov["circuit"])
                if len(rec) > 1:
                    ov_list.append(rec)
            current = list(self._spec_keys[self._current_pos]) if 0 <= self._current_pos < len(self._spec_keys) else None
        else:
            p = self._pending_link_state or {}
            kept = p.get("kept") or []
            ov_list = p.get("overrides") or []
            current = p.get("current")

        return {
            "sources": sources,
            "source_name": self._source_name,
            "from_eis_link": bool(self._from_eis_link),
            "link_source": self._link_source,
            "zim_sign": str(self.cb_sign.currentData() or "auto"),
            "template": self._current_template_key(),
            "custom_cdc": self.cb_custom_cdc.currentText().strip(),
            "weighting": str(self.cb_weight.currentData() or "modulus"),
            "f_min": self.ed_fmin.text().strip(),
            "f_max": self.ed_fmax.text().strip(),
            "exclude_inductive": bool(self.sw_excl_ind.isChecked()),
            "origin": bool(self.sw_origin.isChecked()),
            "kept": kept,
            "overrides": ov_list,
            "current": current,
        }

    def reset_project_state(self) -> None:
        self.spectra.clear()
        self._spec_keys.clear()
        self.results.clear()
        self.overrides.clear()
        self._auto_splits.clear()
        self._last_import_sources.clear()
        self._source_name = "EIS"
        self._from_eis_link = False
        self._link_source = ""
        self._pending_link_state = None
        self._current_pos = -1
        self.last_zip = None
        self._last_has_inductor = None
        self.link_banner.hide()
        self.banner.hide()
        self.pbar.setRange(0, 1)
        self.pbar.setValue(0)
        self.lb_prog.setText("")
        self._set_check(None, None)
        self._load_settings()
        self._syncing_ui = True
        try:
            self._on_template_changed()
            # 恢复用户 QSettings 里的排除感抗点设置（不被模板默认盖掉）
            self.sw_excl_ind.setChecked(self.settings.value("fit/exclude_inductive", True, type=bool))
        finally:
            self._syncing_ui = False
        self._refresh_spectra_table()
        self._select_spectrum(-1)
        self._rebuild_trend_controls()
        self._sync_action_buttons()

    def load_project_state(self, state, paths) -> list[str]:
        notes: list[str] = []
        self.reset_project_state()
        if not isinstance(state, dict):
            return notes

        self._syncing_ui = True
        try:
            sign = state.get("zim_sign", "auto")
            s_idx = self.cb_sign.findData(sign)
            if s_idx >= 0:
                self.cb_sign.setCurrentIndex(s_idx)
            else:
                self.cb_sign.setCurrentIndex(0)
                notes.append("EIS 拟合：虚部符号无效，已用默认")

            tmpl = state.get("template", "auto")
            t_idx = self.cb_template.findData(tmpl)
            if t_idx >= 0:
                self.cb_template.setCurrentIndex(t_idx)
            else:
                self.cb_template.setCurrentIndex(0)
                notes.append("EIS 拟合：电路模板无效，已用默认")

            custom_cdc = state.get("custom_cdc", "")
            if isinstance(custom_cdc, str):
                self.cb_custom_cdc.blockSignals(True)
                self.cb_custom_cdc.setEditText(custom_cdc)
                self.cb_custom_cdc.blockSignals(False)
            elif custom_cdc is not None:
                notes.append("EIS 拟合：自定义电路无效，已清空")

            self._on_template_changed()

            weight = state.get("weighting", "modulus")
            w_idx = self.cb_weight.findData(weight)
            if w_idx >= 0:
                self.cb_weight.setCurrentIndex(w_idx)
            else:
                self.cb_weight.setCurrentIndex(0)
                notes.append("EIS 拟合：权重设置无效，已用默认")

            for key, label, ed in (("f_min", "频率下限", self.ed_fmin), ("f_max", "频率上限", self.ed_fmax)):
                val = state.get(key, "")
                if isinstance(val, (str, int, float)) and not isinstance(val, bool):
                    ed.setText(str(val))
                elif val is not None:
                    notes.append(f"EIS 拟合：{label}无效，已清空")

            excl = state.get("exclude_inductive")
            if isinstance(excl, bool):
                self.sw_excl_ind.setChecked(excl)
            elif excl is not None:
                notes.append("EIS 拟合：排除高频感抗点设置无效，已用默认")

            origin = state.get("origin")
            if isinstance(origin, bool):
                self.sw_origin.setChecked(origin)
            elif origin is not None:
                notes.append("EIS 拟合：导出 Origin 脚本设置无效，已用默认")
        finally:
            self._syncing_ui = False

        source_name = state.get("source_name") if isinstance(state.get("source_name"), str) and state.get("source_name") else "EIS"
        from_link = bool(state.get("from_eis_link", False))
        link_source = state.get("link_source") if isinstance(state.get("link_source"), str) else ""
        kept_raw = state.get("kept") if isinstance(state.get("kept"), list) else []
        ov_raw = state.get("overrides") if isinstance(state.get("overrides"), list) else []
        cur_raw = state.get("current")

        raw_sources = state.get("sources") if isinstance(state.get("sources"), list) else []
        found_paths: list[str] = []
        missing_ids: list[str] = []
        for fid in raw_sources:
            if isinstance(fid, str) and fid in paths:
                found_paths.append(paths[fid])
            elif fid is not None:
                missing_ids.append(str(fid))

        if from_link and not found_paths:
            self._source_name = source_name
            self._from_eis_link = True
            self._link_source = link_source
            self._pending_link_state = {
                "kept": kept_raw,
                "overrides": ov_raw,
                "current": cur_raw,
            }
            notes.append("EIS 拟合：这些谱来自原位 EIS 分段的临时文件，请在分段页重新送入")
            return notes

        for fid in missing_ids:
            notes.append(f"EIS 拟合：找不到数据文件（{fid}），已跳过")

        if not found_paths:
            return notes

        sign_val = str(self.cb_sign.currentData() or "auto")
        plan = {
            "found_paths": found_paths,
            "source_name": source_name,
            "from_eis_link": from_link,
            "link_source": link_source,
            "kept": kept_raw,
            "overrides": ov_raw,
            "current": cur_raw,
        }

        def job(log, progress, should_stop):
            loaded: list[Spectrum] = []
            errs: list[str] = []
            for idx_p, p in enumerate(found_paths):
                if should_stop():
                    break
                try:
                    loaded.extend(load_spectra(p, log=log, zim_sign=sign_val))
                except Exception as exc:
                    errs.append(f"{os.path.basename(p)}：{exc}")
                    log(f"[读取失败] {p}：{exc}")
                progress(idx_p + 1, len(found_paths))
            if len(found_paths) > 1:
                for i, sp in enumerate(loaded, start=1):
                    sp.index = i
            return loaded, errs, plan

        self._start_worker(job, self._on_project_loaded, "load", "EIS 拟合：正在读取工程数据…")
        return notes

    def _on_project_loaded(self, payload) -> None:
        loaded, errs, plan = payload
        loaded_keys = _compute_spec_keys(loaded)

        kept_keys = [k for k in (self._parse_spec_key(x) for x in plan.get("kept") or []) if k is not None]
        if kept_keys:
            by_key = {k: i for i, k in enumerate(loaded_keys)}
            final_specs: list[Spectrum] = []
            final_keys: list[tuple[str, str, int]] = []
            miss_kept = []
            for k in kept_keys:
                if k in by_key:
                    idx = by_key[k]
                    final_specs.append(loaded[idx])
                    final_keys.append(k)
                else:
                    miss_kept.append(f"{k[0]}/{k[1]}" if k[0] else k[1])
            if final_specs:
                self.spectra = final_specs
                self._spec_keys = final_keys
                if miss_kept:
                    self.log.append(f"[工程] 有 {len(miss_kept)} 条之前保留的谱未能对上：{'、'.join(miss_kept)}")
            else:
                self.spectra = loaded
                self._spec_keys = loaded_keys
                if loaded:
                    self.log.append("[工程] 之前保留的谱名未能对上，已载入全部谱。")
        else:
            self.spectra = loaded
            self._spec_keys = loaded_keys

        self.results = [None] * len(self.spectra)
        self.overrides = {}
        self._auto_splits = {}
        self._last_import_sources = list(plan["found_paths"])
        self._source_name = plan["source_name"]
        self._from_eis_link = bool(plan["from_eis_link"])
        self._link_source = plan.get("link_source", "")
        self._set_check(None, None)

        key_to_pos = {k: i for i, k in enumerate(self._spec_keys)}
        for rec in plan.get("overrides") or []:
            if not isinstance(rec, dict):
                continue
            k = self._parse_spec_key(rec.get("key"))
            if k is None or k not in key_to_pos:
                continue
            pos = key_to_pos[k]
            ov, warns = self._sanitize_override_for_spec(rec, self.spectra[pos].freq.size)
            if ov:
                self.overrides[pos] = ov
            for w in warns:
                self.log.append(f"[工程] {self.spectra[pos].name}：{w}")

        cur_key = self._parse_spec_key(plan.get("current"))
        if cur_key is not None and cur_key in key_to_pos:
            sel = key_to_pos[cur_key]
        else:
            sel = 0 if self.spectra else -1

        self.pbar.setRange(0, 1)
        self.pbar.setValue(0)
        self._refresh_spectra_table()
        self._select_spectrum(sel)
        self._rebuild_trend_controls()
        self._sync_action_buttons()

        if self._from_eis_link and self.spectra:
            src_txt = self._link_source or self._source_name
            self.link_banner.show_message(
                f"<b>来自原位 EIS 分段</b>：{src_txt}，已从工程恢复 {len(self.spectra)} 条谱。",
                "info",
                [("← 返回 EIS 分段", self.back_to_eis.emit)],
            )
        if errs:
            self.banner.show_message("<b>部分数据读取失败</b>：" + "<br>".join(errs), "error")
        self.status.emit(f"EIS 拟合：已载入 {len(self.spectra)} 条谱")
