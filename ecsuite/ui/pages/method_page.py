# -*- coding: utf-8 -*-
"""方法生成器页：按电池类型与参数自动生成辰华 (.mcr) / 东华 (.xml) 实验方法。"""
import json
import math
import os
from pathlib import Path

from PyQt5 import QtCore, QtWidgets
from PyQt5.QtCore import Qt

from ...core.methods import (
    CHI_DEFAULT_CP_TIME_LIMIT,
    DONGHUA_DEFAULT_CP_TIME_LIMIT,
    CVParams,
    CellType,
    InsituParams,
    build_cv_steps,
    build_insitu_steps,
    chi_macro,
    cp_split_count,
    donghua_xml,
    estimate_max_cp_time,
    fmt_num,
    initial_eis_count,
    insitu_warnings,
    make_points,
    validate_cv,
    validate_insitu,
)
from ..instrument import normalize_instrument
from ..widgets import (
    Banner,
    Card,
    Msg,
    Page,
    PathEdit,
    Switch,
    button,
    hline,
    muted,
    reveal_in_explorer,
)

CELL_TYPE_INFO = {
    CellType.CATHODE: (
        "正极半电池",
        "先充电：化成 充到上限 → 放到下限；先充电阶梯，再放电阶梯；CV 从下限开始向上扫",
    ),
    CellType.ANODE: (
        "负极半电池",
        "先放电：化成 放到下限 → 充到上限；先放电阶梯，再充电阶梯；CV 从上限开始向下扫",
    ),
    CellType.FULL: (
        "全电池",
        "先充电（电位为全电池电压，无参比电极）：化成 充到上限 → 放到下限；先充电阶梯，再放电阶梯；CV 从下限开始向上扫",
    ),
}

DEFAULT_CV_ROWS = [
    ("0.1", "3"),
    ("0.2", "2"),
    ("0.4", "2"),
    ("0.6", "2"),
    ("0.8", "2"),
    ("1", "2"),
]


class _StepPointsDialog(QtWidgets.QDialog):
    """按步长生成电压取点的小弹窗。"""

    def __init__(self, title: str, start_default: str, end_default: str, step_default: str = "0.1", parent=None):
        super().__init__(parent)
        self.setWindowTitle(title)
        self.setModal(True)
        self.setMinimumWidth(300)

        lay = QtWidgets.QVBoxLayout(self)
        lay.setContentsMargins(20, 18, 20, 16)
        lay.setSpacing(10)

        form = QtWidgets.QFormLayout()
        form.setSpacing(8)
        self.ed_from = QtWidgets.QLineEdit(start_default)
        self.ed_to = QtWidgets.QLineEdit(end_default)
        self.ed_step = QtWidgets.QLineEdit(step_default)
        form.addRow("起始电压 (V)", self.ed_from)
        form.addRow("结束电压 (V)", self.ed_to)
        form.addRow("步长 (V)", self.ed_step)
        lay.addLayout(form)

        row = QtWidgets.QHBoxLayout()
        row.addStretch(1)
        row.addWidget(button("取消", on_click=self.reject))
        row.addWidget(button("生成", "primary", on_click=self.accept))
        lay.addLayout(row)


class MethodPage(Page):
    def __init__(self, settings, instrument="donghua"):
        super().__init__(
            "方法生成器",
            "根据电池类型与电位 / 扫速参数自动生成标准实验流程，支持预览每一步并导出为仪器可直接运行的方法文件。",
        )
        self.settings = settings
        self.instrument = normalize_instrument(instrument)
        self._loading_state = False
        self._start_custom = False
        self._end_custom = False
        self._cp_limit_custom = False
        self._rendered_bytes = None
        self._last_steps = []
        self._last_params = None
        self._last_saved = None
        self._cur_key = None

        self.banner = Banner()
        self.body.addWidget(self.banner)

        # ---------------- 1. 实验与电池类型
        c1 = Card("1. 实验与电池类型")
        self.lb_output = QtWidgets.QLabel()
        self.lb_output.setObjectName("InstBadge")
        c1.head.addWidget(self.lb_output)

        exp_row = QtWidgets.QHBoxLayout()
        exp_row.setSpacing(18)
        exp_row.addWidget(QtWidgets.QLabel("实验类型："))
        self.rb_insitu = QtWidgets.QRadioButton("原位 EIS")
        self.rb_cv = QtWidgets.QRadioButton("CV")
        self.rb_insitu.setChecked(True)
        self.grp_exp = QtWidgets.QButtonGroup(self)
        self.grp_exp.addButton(self.rb_insitu)
        self.grp_exp.addButton(self.rb_cv)
        exp_row.addWidget(self.rb_insitu)
        exp_row.addWidget(self.rb_cv)
        exp_row.addStretch(1)
        c1.add(exp_row)

        cell_row = QtWidgets.QHBoxLayout()
        cell_row.setSpacing(18)
        cell_row.addWidget(QtWidgets.QLabel("电池类型："))
        self.rb_cathode = QtWidgets.QRadioButton("正极半电池")
        self.rb_anode = QtWidgets.QRadioButton("负极半电池")
        self.rb_full = QtWidgets.QRadioButton("全电池")
        self.rb_cathode.setChecked(True)
        self.grp_cell = QtWidgets.QButtonGroup(self)
        for rb in (self.rb_cathode, self.rb_anode, self.rb_full):
            self.grp_cell.addButton(rb)
            cell_row.addWidget(rb)
        cell_row.addStretch(1)
        c1.add(cell_row)

        self.lb_cell_desc = muted("")
        c1.add(self.lb_cell_desc)
        self.body.addWidget(c1)

        # ---------------- 2. 参数设置
        c2 = Card("2. 实验参数", "带 * 为必填项，单位均已在标签中注明")

        # 公共电位窗口 + CHI 路径
        common_form = QtWidgets.QFormLayout()
        common_form.setHorizontalSpacing(14)
        common_form.setVerticalSpacing(8)
        win_row = QtWidgets.QHBoxLayout()
        win_row.setSpacing(10)
        self.ed_upper = QtWidgets.QLineEdit()
        self.ed_upper.setPlaceholderText("例如 4.5")
        self.ed_lower = QtWidgets.QLineEdit()
        self.ed_lower.setPlaceholderText("例如 2.5")
        win_row.addWidget(QtWidgets.QLabel("上限 (V) *"))
        win_row.addWidget(self.ed_upper, 1)
        win_row.addSpacing(8)
        win_row.addWidget(QtWidgets.QLabel("下限 (V) *"))
        win_row.addWidget(self.ed_lower, 1)
        common_form.addRow("电位窗口", win_row)

        self.folder_row_widget = QtWidgets.QWidget()
        f_col = QtWidgets.QVBoxLayout(self.folder_row_widget)
        f_col.setContentsMargins(0, 0, 0, 0)
        f_col.setSpacing(4)
        f_lay = QtWidgets.QHBoxLayout()
        f_lay.setContentsMargins(0, 0, 0, 0)
        f_lay.setSpacing(8)
        self.ed_folder = PathEdit("dir", placeholder=r"纯 ASCII 路径，如 C:\chi\data（写入宏的 folder: 行）")
        f_lay.addWidget(self.ed_folder, 1)
        f_lay.addWidget(button("浏览…", on_click=self._pick_folder, min_width=84))
        f_col.addLayout(f_lay)
        self.lb_folder_hint = muted("该文件夹必须在仪器电脑上已存在", wrap=False)
        f_col.addWidget(self.lb_folder_hint)
        self.lb_folder = QtWidgets.QLabel("保存文件夹 *")
        common_form.addRow(self.lb_folder, self.folder_row_widget)
        c2.add(common_form)
        c2.add(hline())

        # 按实验切换的参数面板（QStackedWidget）
        self.param_stack = QtWidgets.QStackedWidget()
        self.param_stack.addWidget(self._build_insitu_panel())
        self.param_stack.addWidget(self._build_cv_panel())
        c2.add(self.param_stack)
        self.body.addWidget(c2)

        # ---------------- 3. 检查、预览与保存
        c3 = Card("3. 检查、预览与导出")
        self.warn_banner = Banner(closable=False)
        c3.add(self.warn_banner)

        act_row = QtWidgets.QHBoxLayout()
        act_row.setSpacing(10)
        self.bt_preview = button("检查并预览", "accent-outline", on_click=self.check_and_preview, min_width=130)
        self.bt_save = button("保存…", "primary", on_click=self.save, min_width=120)
        self.bt_save.setEnabled(False)
        self.lb_summary = muted("请填写参数后点击“检查并预览”")
        act_row.addWidget(self.bt_preview)
        act_row.addWidget(self.bt_save)
        act_row.addSpacing(6)
        act_row.addWidget(self.lb_summary, 1)
        c3.add(act_row)

        self.tbl_preview = QtWidgets.QTableWidget(0, 5)
        self.tbl_preview.setHorizontalHeaderLabels(["序号", "类型", "目标电压", "文件名", "说明"])
        self.tbl_preview.setEditTriggers(QtWidgets.QAbstractItemView.NoEditTriggers)
        self.tbl_preview.setSelectionBehavior(QtWidgets.QAbstractItemView.SelectRows)
        self.tbl_preview.setAlternatingRowColors(True)
        self.tbl_preview.verticalHeader().setVisible(False)
        self.tbl_preview.setMinimumHeight(220)
        hdr = self.tbl_preview.horizontalHeader()
        hdr.setSectionResizeMode(0, QtWidgets.QHeaderView.ResizeToContents)
        hdr.setSectionResizeMode(1, QtWidgets.QHeaderView.ResizeToContents)
        hdr.setSectionResizeMode(2, QtWidgets.QHeaderView.ResizeToContents)
        hdr.setSectionResizeMode(3, QtWidgets.QHeaderView.ResizeToContents)
        hdr.setSectionResizeMode(4, QtWidgets.QHeaderView.Stretch)
        c3.add(self.tbl_preview, 1)

        self.lb_note = muted("")
        c3.add(self.lb_note)
        self.body.addWidget(c3, 1)

        # S1: 通过 QButtonGroup.buttonToggled 响应两个方向的切换，只在 checked=True 时处理
        self.grp_exp.buttonToggled.connect(self._on_group_toggled)
        self.grp_cell.buttonToggled.connect(self._on_group_toggled)

        self.ed_upper.textChanged.connect(self._on_window_changed)
        self.ed_lower.textChanged.connect(self._on_window_changed)
        self.ed_cv_start.textEdited.connect(self._mark_start_custom)
        self.ed_cv_end.textEdited.connect(self._mark_end_custom)
        self.ed_cp_limit.textEdited.connect(self._mark_cp_limit_custom)
        self.sw_from_ocp.toggled.connect(self._sync_ui_visibility)

        self._connect_invalidation()

        # 初始化显示与持久化状态
        self._cur_key = self._state_key()
        self._sync_ui_visibility()
        self._load_state(self._cur_key)
        self._update_adv_header()

    # ---------- 子面板构造
    def _build_insitu_panel(self):
        w = QtWidgets.QWidget()
        lay = QtWidgets.QVBoxLayout(w)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(10)

        # 核心参数两列排布
        grid = QtWidgets.QGridLayout()
        grid.setHorizontalSpacing(14)
        grid.setVerticalSpacing(8)

        self.ed_current_ma = QtWidgets.QLineEdit()
        self.ed_current_ma.setPlaceholderText("例如 0.1（内部换算为 A）")
        self.ed_capacity = QtWidgets.QLineEdit()
        self.ed_capacity.setPlaceholderText("可选，用于估算耗时并自动拆分")

        self.sp_ocp_eis = QtWidgets.QSpinBox()
        self.sp_ocp_eis.setRange(0, 20)
        self.sp_ocp_eis.setValue(1)

        self.sw_formation = Switch("包含化成循环", True)
        self.cb_form_eis = QtWidgets.QComboBox()
        self.cb_form_eis.addItem("开路（前后各一次）", "ocp")
        self.cb_form_eis.addItem("截止电压处", "cutoff")
        self.sw_formation.toggled.connect(self.cb_form_eis.setEnabled)

        self.ed_f_high = QtWidgets.QLineEdit("100000")
        self.ed_f_low = QtWidgets.QLineEdit("0.1")
        self.ed_amp_mv = QtWidgets.QLineEdit("5")
        self.lb_amp = QtWidgets.QLabel("振幅 (mV)")
        self.sp_pts_dec = QtWidgets.QSpinBox()
        self.sp_pts_dec.setRange(1, 100)
        self.sp_pts_dec.setValue(10)
        self.lb_pts_dec = QtWidgets.QLabel("每十倍频点数")

        grid.addWidget(QtWidgets.QLabel("恒流电流 (mA) *"), 0, 0)
        grid.addWidget(self.ed_current_ma, 0, 1)
        grid.addWidget(QtWidgets.QLabel("容量 (mAh，可选)"), 0, 2)
        grid.addWidget(self.ed_capacity, 0, 3)

        grid.addWidget(QtWidgets.QLabel("开路 EIS 次数"), 1, 0)
        grid.addWidget(self.sp_ocp_eis, 1, 1)
        grid.addWidget(self.sw_formation, 1, 2)
        grid.addWidget(self.cb_form_eis, 1, 3)

        grid.addWidget(QtWidgets.QLabel("频率上限 (Hz)"), 2, 0)
        grid.addWidget(self.ed_f_high, 2, 1)
        grid.addWidget(QtWidgets.QLabel("频率下限 (Hz)"), 2, 2)
        grid.addWidget(self.ed_f_low, 2, 3)

        grid.addWidget(self.lb_amp, 3, 0)
        grid.addWidget(self.ed_amp_mv, 3, 1)
        grid.addWidget(self.lb_pts_dec, 3, 2)
        grid.addWidget(self.sp_pts_dec, 3, 3)

        grid.setColumnStretch(1, 1)
        grid.setColumnStretch(3, 1)
        lay.addLayout(grid)

        # 电压阶梯取点（充电 / 放电并排）
        pts_row = QtWidgets.QHBoxLayout()
        pts_row.setSpacing(12)

        def _pts_col(title, which):
            box = QtWidgets.QVBoxLayout()
            box.setSpacing(6)
            h = QtWidgets.QHBoxLayout()
            h.addWidget(QtWidgets.QLabel(title))
            h.addStretch(1)
            h.addWidget(button("按步长生成…", "ghost", on_click=lambda: self._open_step_dialog(which)))
            box.addLayout(h)
            ed = QtWidgets.QPlainTextEdit()
            ed.setPlaceholderText("每行一个电压值 (V)，可留空")
            ed.setMinimumHeight(176)
            ed.setMaximumHeight(220)
            box.addWidget(ed)
            return box, ed

        c_box, self.ed_charge_pts = _pts_col("充电阶梯电压点 (V)（递增）", "charge")
        d_box, self.ed_discharge_pts = _pts_col("放电阶梯电压点 (V)（递减）", "discharge")
        pts_row.addLayout(c_box, 1)
        pts_row.addLayout(d_box, 1)
        lay.addLayout(pts_row)

        # 可折叠的高级时序参数（标题实时展示当前值，避免隐式改变结果）
        self.bt_adv_toggle = button("", "ghost", on_click=self._toggle_adv)
        self.bt_adv_toggle.setStyleSheet("text-align: left; padding-left: 2px;")
        lay.addWidget(self.bt_adv_toggle)

        self.adv_box = QtWidgets.QWidget()
        adv_g = QtWidgets.QGridLayout(self.adv_box)
        adv_g.setContentsMargins(12, 4, 0, 4)
        adv_g.setHorizontalSpacing(14)
        adv_g.setVerticalSpacing(6)
        self.ed_qt = QtWidgets.QLineEdit("0")
        self.ed_cp_limit = QtWidgets.QLineEdit(self._default_cp_limit_text())
        self.ed_cp_interval = QtWidgets.QLineEdit("10")
        adv_g.addWidget(QtWidgets.QLabel("测前静置 qt (s)"), 0, 0)
        adv_g.addWidget(self.ed_qt, 0, 1)
        adv_g.addWidget(QtWidgets.QLabel("恒流时间上限 (s)"), 0, 2)
        adv_g.addWidget(self.ed_cp_limit, 0, 3)
        adv_g.addWidget(QtWidgets.QLabel("恒流记录间隔 (s)"), 0, 4)
        adv_g.addWidget(self.ed_cp_interval, 0, 5)
        adv_g.setColumnStretch(1, 1)
        adv_g.setColumnStretch(3, 1)
        adv_g.setColumnStretch(5, 1)
        self.adv_box.setVisible(False)
        lay.addWidget(self.adv_box)

        return w

    def _build_cv_panel(self):
        w = QtWidgets.QWidget()
        lay = QtWidgets.QVBoxLayout(w)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(10)

        grid = QtWidgets.QGridLayout()
        grid.setHorizontalSpacing(14)
        grid.setVerticalSpacing(8)
        self.lb_cv_start = QtWidgets.QLabel("起始电位 (V)")
        self.ed_cv_start = QtWidgets.QLineEdit()
        self.ed_cv_start.setPlaceholderText("默认按电池类型自动填写")
        self.lb_cv_end = QtWidgets.QLabel("终止电位 (V)")
        self.ed_cv_end = QtWidgets.QLineEdit()
        self.ed_cv_end.setPlaceholderText("默认按电池类型自动填写")
        self.ed_cv_qt = QtWidgets.QLineEdit("0")
        self.ed_cv_si_mv = QtWidgets.QLineEdit("1")
        self.sw_from_ocp = Switch("从开路电位开始", True)

        grid.addWidget(self.lb_cv_start, 0, 0)
        grid.addWidget(self.ed_cv_start, 0, 1)
        grid.addWidget(self.lb_cv_end, 0, 2)
        grid.addWidget(self.ed_cv_end, 0, 3)
        grid.addWidget(QtWidgets.QLabel("静置时间 qt (s)"), 1, 0)
        grid.addWidget(self.ed_cv_qt, 1, 1)
        grid.addWidget(QtWidgets.QLabel("电位间隔 (mV)"), 1, 2)
        grid.addWidget(self.ed_cv_si_mv, 1, 3)
        grid.addWidget(self.sw_from_ocp, 2, 0, 1, 2)
        self.lb_cv_cl_hint = muted("辰华宏中 cl = 圈数 × 2（段数）", wrap=False)
        grid.addWidget(self.lb_cv_cl_hint, 2, 2, 1, 2)
        self.lb_cv_ocp_hint = muted("", wrap=True)
        grid.addWidget(self.lb_cv_ocp_hint, 3, 0, 1, 4)
        grid.setColumnStretch(1, 1)
        grid.setColumnStretch(3, 1)
        lay.addLayout(grid)

        # 扫速 / 圈数表
        head_row = QtWidgets.QHBoxLayout()
        head_row.addWidget(QtWidgets.QLabel("扫速与循环圈数"))
        head_row.addStretch(1)
        head_row.addWidget(button("添加行", "ghost", on_click=self._add_cv_row))
        head_row.addWidget(button("删除选中行", "ghost", on_click=self._del_cv_row))
        lay.addLayout(head_row)

        self.tbl_cv = QtWidgets.QTableWidget(0, 2)
        self.tbl_cv.setHorizontalHeaderLabels(["扫速 (mV/s)", "圈数"])
        self.tbl_cv.verticalHeader().setVisible(False)
        self.tbl_cv.setMinimumHeight(185)
        self.tbl_cv.horizontalHeader().setSectionResizeMode(QtWidgets.QHeaderView.Stretch)
        self._set_cv_rows(DEFAULT_CV_ROWS)
        lay.addWidget(self.tbl_cv)

        return w

    # ---------- 默认值与状态读写
    def _default_cp_limit_text(self) -> str:
        val = CHI_DEFAULT_CP_TIME_LIMIT if self.instrument == "chi" else DONGHUA_DEFAULT_CP_TIME_LIMIT
        return fmt_num(val)

    def experiment_type(self) -> str:
        return "cv" if self.rb_cv.isChecked() else "insitu"

    def cell_type(self) -> CellType:
        if self.rb_anode.isChecked():
            return CellType.ANODE
        if self.rb_full.isChecked():
            return CellType.FULL
        return CellType.CATHODE

    def set_experiment_type(self, exp: str):
        (self.rb_cv if exp == "cv" else self.rb_insitu).setChecked(True)

    def set_cell_type(self, ct: CellType):
        if ct == CellType.ANODE:
            self.rb_anode.setChecked(True)
        elif ct == CellType.FULL:
            self.rb_full.setChecked(True)
        else:
            self.rb_cathode.setChecked(True)

    def _state_key(self) -> str:
        return f"method_state/{self.instrument}_{self.experiment_type()}_{self.cell_type().value}"

    def _snapshot_state(self) -> dict:
        return {
            "upper": self.ed_upper.text(),
            "lower": self.ed_lower.text(),
            "folder": self.ed_folder.text(),
            "current_ma": self.ed_current_ma.text(),
            "capacity": self.ed_capacity.text(),
            "ocp_eis": self.sp_ocp_eis.value(),
            "do_formation": self.sw_formation.isChecked(),
            "formation_eis": self.cb_form_eis.currentData(),
            "f_high": self.ed_f_high.text(),
            "f_low": self.ed_f_low.text(),
            "amp_mv": self.ed_amp_mv.text(),
            "pts_dec": self.sp_pts_dec.value(),
            "charge_pts": self.ed_charge_pts.toPlainText(),
            "discharge_pts": self.ed_discharge_pts.toPlainText(),
            "qt": self.ed_qt.text(),
            "cp_limit": self.ed_cp_limit.text(),
            "cp_limit_custom": self._cp_limit_custom,
            "cp_interval": self.ed_cp_interval.text(),
            "cv_start": self.ed_cv_start.text(),
            "cv_end": self.ed_cv_end.text(),
            "start_custom": self._start_custom,
            "end_custom": self._end_custom,
            "cv_qt": self.ed_cv_qt.text(),
            "cv_si_mv": self.ed_cv_si_mv.text(),
            "from_ocp": self.sw_from_ocp.isChecked(),
            "cv_rows": self._get_cv_rows_raw(),
        }

    def _save_state(self, key: str):
        if not key or self._loading_state:
            return
        self.settings.setValue(key, json.dumps(self._snapshot_state(), ensure_ascii=False))

    def _reset_defaults(self):
        self.ed_upper.setText("")
        self.ed_lower.setText("")
        self.ed_folder.setText("")
        self.ed_current_ma.setText("")
        self.ed_capacity.setText("")
        self.sp_ocp_eis.setValue(1)
        self.sw_formation.setChecked(True)
        self.cb_form_eis.setCurrentIndex(0)
        self.ed_f_high.setText("100000")
        self.ed_f_low.setText("0.1")
        self.ed_amp_mv.setText("5")
        self.sp_pts_dec.setValue(10)
        self.ed_charge_pts.setPlainText("")
        self.ed_discharge_pts.setPlainText("")
        self.ed_qt.setText("0")
        self._cp_limit_custom = False
        self.ed_cp_limit.setText(self._default_cp_limit_text())
        self.ed_cp_interval.setText("10")
        self._start_custom = False
        self._end_custom = False
        self.ed_cv_start.setText("")
        self.ed_cv_end.setText("")
        self.ed_cv_qt.setText("0")
        self.ed_cv_si_mv.setText("1")
        self.sw_from_ocp.setChecked(True)
        self._set_cv_rows(DEFAULT_CV_ROWS)

    def _load_state(self, key: str):
        self._loading_state = True
        try:
            raw = self.settings.value(key, "")
            if not raw:
                self._reset_defaults()
                return
            try:
                d = json.loads(raw)
            except Exception:
                self._reset_defaults()
                return
            self.ed_upper.setText(d.get("upper", ""))
            self.ed_lower.setText(d.get("lower", ""))
            self.ed_folder.setText(d.get("folder", ""))
            self.ed_current_ma.setText(d.get("current_ma", ""))
            self.ed_capacity.setText(d.get("capacity", ""))
            self.sp_ocp_eis.setValue(int(d.get("ocp_eis", 1)))
            self.sw_formation.setChecked(bool(d.get("do_formation", True)))
            idx = self.cb_form_eis.findData(d.get("formation_eis", "ocp"))
            self.cb_form_eis.setCurrentIndex(max(idx, 0))
            self.ed_f_high.setText(d.get("f_high", "100000"))
            self.ed_f_low.setText(d.get("f_low", "0.1"))
            self.ed_amp_mv.setText(d.get("amp_mv", "5"))
            self.sp_pts_dec.setValue(int(d.get("pts_dec", 10)))
            self.ed_charge_pts.setPlainText(d.get("charge_pts", ""))
            self.ed_discharge_pts.setPlainText(d.get("discharge_pts", ""))
            self.ed_qt.setText(d.get("qt", "0"))
            self._cp_limit_custom = bool(d.get("cp_limit_custom", False))
            self.ed_cp_limit.setText(
                d.get("cp_limit", self._default_cp_limit_text())
                if self._cp_limit_custom else self._default_cp_limit_text()
            )
            self.ed_cp_interval.setText(d.get("cp_interval", "10"))
            self._start_custom = bool(d.get("start_custom", False))
            self._end_custom = bool(d.get("end_custom", False))
            self.ed_cv_start.setText(d.get("cv_start", ""))
            self.ed_cv_end.setText(d.get("cv_end", ""))
            self.ed_cv_qt.setText(d.get("cv_qt", "0"))
            self.ed_cv_si_mv.setText(d.get("cv_si_mv", "1"))
            self.sw_from_ocp.setChecked(bool(d.get("from_ocp", True)))
            rows = d.get("cv_rows") or DEFAULT_CV_ROWS
            self._set_cv_rows(rows)
        finally:
            self._loading_state = False
            self._sync_ui_visibility()
            self._update_adv_header()
            self._invalidate_preview()

    def set_instrument(self, name):
        new_inst = normalize_instrument(name)
        if new_inst == self.instrument and self._cur_key is not None:
            self._sync_ui_visibility()
            return
        if self._cur_key:
            self._save_state(self._cur_key)
        self.instrument = new_inst
        self._cur_key = self._state_key()
        self._sync_ui_visibility()
        self._load_state(self._cur_key)

    def _on_group_toggled(self, _button, checked):
        if checked:
            self._on_mode_changed()

    def _on_mode_changed(self):
        if self._loading_state:
            return
        new_key = self._state_key()
        if new_key == self._cur_key:
            self._sync_ui_visibility()
            return
        if self._cur_key:
            self._save_state(self._cur_key)
        self._cur_key = new_key
        self._sync_ui_visibility()
        self._load_state(self._cur_key)

    def _sync_ui_visibility(self, *_):
        is_chi = self.instrument == "chi"
        is_cv = self.experiment_type() == "cv"
        ct = self.cell_type()

        self.lb_output.setText("输出：辰华 .mcr" if is_chi else "输出：东华 .xml")
        self.lb_cell_desc.setText(CELL_TYPE_INFO[ct][1])
        self.param_stack.setCurrentIndex(1 if is_cv else 0)

        # CHI 专用 / 东华专用控件显隐与标签
        self.lb_folder.setVisible(is_chi)
        self.folder_row_widget.setVisible(is_chi)
        self.lb_amp.setText("振幅 (mV，半峰峰值)" if is_chi else "振幅 (mV，有效值 RMS)")
        self.lb_pts_dec.setVisible(not is_chi)
        self.sp_pts_dec.setVisible(not is_chi)
        self.lb_cv_cl_hint.setVisible(is_chi)

        # A2: 东华模式下隐藏“终止电位”
        self.lb_cv_end.setVisible(is_chi)
        self.ed_cv_end.setVisible(is_chi)

        # M2 + A6: 东华开启从开路开始时禁用起始电位并说明；辰华开启从开路开始时提示 0.01 V 间距要求
        from_ocp = self.sw_from_ocp.isChecked()
        if not is_chi and from_ocp:
            self.ed_cv_start.setEnabled(False)
            self.lb_cv_ocp_hint.setText("东华从开路电位直接扫向顶点 1（自定义起始电位在关闭“从开路电位开始”后生效）")
            self.lb_cv_ocp_hint.setVisible(True)
        elif is_chi and from_ocp:
            self.ed_cv_start.setEnabled(True)
            self.lb_cv_ocp_hint.setText("提示：开路电位与起始电位需相差至少 0.01 V，否则辰华预扫描 LSV 会报错。")
            self.lb_cv_ocp_hint.setVisible(True)
        else:
            self.ed_cv_start.setEnabled(True)
            self.lb_cv_ocp_hint.setText("")
            self.lb_cv_ocp_hint.setVisible(False)

        self.tbl_preview.setColumnHidden(3, not is_chi)

        if is_chi:
            self.lb_note.setText(
                "提示：上机前先在辰华软件里用『宏检查』(macrotest) 检查一遍，再跑一个截短版；"
                "若恒流步已自动拆分为多段，起始电位已越过截止电位的后续分段预期立即结束（首次使用请上机确认）。"
            )
        else:
            self.lb_note.setText("提示：电流按 mA 写入（放电为负、充电为正），与东华方法文件的写法一致；首次使用建议在东华软件中打开核对一遍各步参数。")

    def _on_window_changed(self, *_):
        if self._loading_state:
            return
        ct = self.cell_type()
        up, lo = self.ed_upper.text().strip(), self.ed_lower.text().strip()
        if not self._start_custom:
            self.ed_cv_start.setText(up if ct == CellType.ANODE else lo)
        if not self._end_custom:
            self.ed_cv_end.setText(lo if ct == CellType.ANODE else up)
        self._invalidate_preview()

    def _mark_start_custom(self, text):
        self._start_custom = bool(text.strip())

    def _mark_end_custom(self, text):
        self._end_custom = bool(text.strip())

    def _mark_cp_limit_custom(self, text):
        self._cp_limit_custom = bool(text.strip())

    def _toggle_adv(self):
        self.adv_box.setVisible(not self.adv_box.isVisible())
        self._update_adv_header()

    def _update_adv_header(self, *_):
        arrow = "▾" if self.adv_box.isVisible() else "▸"
        qt = self.ed_qt.text().strip() or "0"
        tl = self.ed_cp_limit.text().strip() or self._default_cp_limit_text()
        si = self.ed_cp_interval.text().strip() or "10"
        self.bt_adv_toggle.setText(f"{arrow} 更多时序参数（测前静置 {qt} s · 恒流上限 {tl} s · 记录间隔 {si} s）")

    def _connect_invalidation(self):
        for ed in (
            self.ed_upper, self.ed_lower, self.ed_folder, self.ed_current_ma, self.ed_capacity,
            self.ed_f_high, self.ed_f_low, self.ed_amp_mv, self.ed_qt, self.ed_cp_limit, self.ed_cp_interval,
            self.ed_cv_start, self.ed_cv_end, self.ed_cv_qt, self.ed_cv_si_mv,
        ):
            ed.textChanged.connect(self._invalidate_preview)
        for ed in (self.ed_qt, self.ed_cp_limit, self.ed_cp_interval):
            ed.textChanged.connect(self._update_adv_header)
        self.ed_charge_pts.textChanged.connect(self._invalidate_preview)
        self.ed_discharge_pts.textChanged.connect(self._invalidate_preview)
        self.sp_ocp_eis.valueChanged.connect(self._invalidate_preview)
        self.sp_pts_dec.valueChanged.connect(self._invalidate_preview)
        self.sw_formation.toggled.connect(self._invalidate_preview)
        self.cb_form_eis.currentIndexChanged.connect(self._invalidate_preview)
        self.sw_from_ocp.toggled.connect(self._invalidate_preview)
        self.tbl_cv.itemChanged.connect(self._invalidate_preview)

    def _invalidate_preview(self, *_):
        self._rendered_bytes = None
        self._last_steps = []
        self._last_params = None
        self.bt_save.setEnabled(False)
        self.tbl_preview.setRowCount(0)
        self.warn_banner.hide()
        self.lb_summary.setText("请填写参数后点击“检查并预览”")

    # ---------- 交互助手
    def _pick_folder(self):
        start = self.ed_folder.path() or self.settings.value("method/last_folder", "")
        d = QtWidgets.QFileDialog.getExistingDirectory(self, "选择数据保存文件夹（写入 CHI 宏）", start)
        if d:
            self.settings.setValue("method/last_folder", d)
            self.ed_folder.setText(os.path.normpath(d))

    def step_dialog_defaults(self, which: str, step: float = 0.1) -> tuple[str, str, str]:
        """
        S2: 默认充电起点 = 下限 + 步长（终点 = 上限），默认放电起点 = 上限 - 步长（终点 = 下限），
        避免生成的首点与电位窗口界限重合导致 CHI 报错（eh == el）。
        """
        try:
            up = float(self.ed_upper.text().strip())
        except ValueError:
            up = 3.0
        try:
            lo = float(self.ed_lower.text().strip())
        except ValueError:
            lo = 0.0

        if which == "charge":
            start = lo + step if (up > lo and lo + step < up) else lo
            return fmt_num(start), fmt_num(up), fmt_num(step)
        else:
            start = up - step if (up > lo and up - step > lo) else up
            return fmt_num(start), fmt_num(lo), fmt_num(step)

    def generate_points(self, which: str, start: float, end: float, step: float):
        pts = make_points(start, end, step)
        text = "\n".join(fmt_num(v) for v in pts)
        if which == "charge":
            self.ed_charge_pts.setPlainText(text)
        else:
            self.ed_discharge_pts.setPlainText(text)
        return pts

    def _open_step_dialog(self, which: str):
        title = "生成充电阶梯电压点" if which == "charge" else "生成放电阶梯电压点"
        a_def, b_def, s_def = self.step_dialog_defaults(which, 0.1)
        dlg = _StepPointsDialog(title, a_def, b_def, s_def, self)
        if dlg.exec_() != QtWidgets.QDialog.Accepted:
            return
        try:
            a = float(dlg.ed_from.text().strip())
            b = float(dlg.ed_to.text().strip())
            step = float(dlg.ed_step.text().strip())
            self.generate_points(which, a, b, step)
        except Exception as e:
            Msg.warn(self, f"无法生成电压点：{e}")

    def _set_cv_rows(self, rows):
        self.tbl_cv.blockSignals(True)
        try:
            self.tbl_cv.setRowCount(0)
            for rate, cyc in rows:
                r = self.tbl_cv.rowCount()
                self.tbl_cv.insertRow(r)
                self.tbl_cv.setItem(r, 0, QtWidgets.QTableWidgetItem(str(rate)))
                self.tbl_cv.setItem(r, 1, QtWidgets.QTableWidgetItem(str(cyc)))
        finally:
            self.tbl_cv.blockSignals(False)

    def _get_cv_rows_raw(self):
        rows = []
        for r in range(self.tbl_cv.rowCount()):
            c0 = self.tbl_cv.item(r, 0)
            c1 = self.tbl_cv.item(r, 1)
            rows.append((c0.text().strip() if c0 else "", c1.text().strip() if c1 else ""))
        return rows

    def _add_cv_row(self):
        r = self.tbl_cv.rowCount()
        self.tbl_cv.insertRow(r)
        self.tbl_cv.setItem(r, 0, QtWidgets.QTableWidgetItem("1"))
        self.tbl_cv.setItem(r, 1, QtWidgets.QTableWidgetItem("2"))
        self._invalidate_preview()

    def _del_cv_row(self):
        sel = sorted({idx.row() for idx in self.tbl_cv.selectedIndexes()}, reverse=True)
        if not sel and self.tbl_cv.rowCount() > 0:
            sel = [self.tbl_cv.rowCount() - 1]
        for r in sel:
            self.tbl_cv.removeRow(r)
        self._invalidate_preview()

    # ---------- 参数解析（G3: 拒绝 NaN / Inf）
    @staticmethod
    def _parse_float(text: str, label: str, required: bool = True, default=None):
        s = text.strip()
        if not s:
            if required:
                return None, f"请填写必填项：{label}。"
            return default, None
        try:
            val = float(s)
        except ValueError:
            return None, f"{label} 不是有效数字：{s!r}。"
        if not math.isfinite(val):
            return None, f"{label} 必须为有限数字（不能为 NaN 或 Inf）：{s!r}。"
        return val, None

    @staticmethod
    def _parse_points_text(text: str, label: str) -> tuple[list[float], list[str]]:
        pts, errs = [], []
        for ln_no, raw in enumerate(text.splitlines(), start=1):
            s = raw.strip()
            if not s:
                continue
            try:
                val = float(s)
            except ValueError:
                errs.append(f"{label} 第 {ln_no} 行不是有效数字：{s!r}。")
                continue
            if not math.isfinite(val):
                errs.append(f"{label} 第 {ln_no} 行必须为有限数字（不能为 NaN 或 Inf）：{s!r}。")
                continue
            pts.append(val)
        return pts, errs

    def _collect_insitu_params(self):
        errors = []
        upper, e = self._parse_float(self.ed_upper.text(), "上限电位 (V)", required=True)
        if e: errors.append(e)
        lower, e = self._parse_float(self.ed_lower.text(), "下限电位 (V)", required=True)
        if e: errors.append(e)
        curr_ma, e = self._parse_float(self.ed_current_ma.text(), "恒流电流 (mA)", required=True)
        if e: errors.append(e)

        folder = self.ed_folder.path()
        if self.instrument == "chi" and not folder:
            errors.append("请填写必填项：保存文件夹（用于 CHI 宏的 folder: 行）。")

        f_high, e = self._parse_float(self.ed_f_high.text(), "频率上限 (Hz)", required=True)
        if e: errors.append(e)
        f_low, e = self._parse_float(self.ed_f_low.text(), "频率下限 (Hz)", required=True)
        if e: errors.append(e)
        amp_mv, e = self._parse_float(self.ed_amp_mv.text(), self.lb_amp.text(), required=True)
        if e: errors.append(e)
        qt, e = self._parse_float(self.ed_qt.text(), "测前静置 qt (s)", required=True)
        if e: errors.append(e)
        cp_limit, e = self._parse_float(self.ed_cp_limit.text(), "恒流时间上限 (s)", required=True)
        if e: errors.append(e)
        cp_interval, e = self._parse_float(self.ed_cp_interval.text(), "恒流记录间隔 (s)", required=True)
        if e: errors.append(e)
        cap_mah, e = self._parse_float(self.ed_capacity.text(), "容量 (mAh)", required=False, default=None)
        if e: errors.append(e)

        c_pts, e_c = self._parse_points_text(self.ed_charge_pts.toPlainText(), "充电阶梯电压点")
        d_pts, e_d = self._parse_points_text(self.ed_discharge_pts.toPlainText(), "放电阶梯电压点")
        errors.extend(e_c)
        errors.extend(e_d)

        if errors:
            return None, errors

        p = InsituParams(
            cell_type=self.cell_type(),
            upper=upper,
            lower=lower,
            current=curr_ma / 1000.0,
            charge_points=c_pts,
            discharge_points=d_pts,
            do_formation=self.sw_formation.isChecked(),
            formation_eis=self.cb_form_eis.currentData(),
            n_ocp_eis=self.sp_ocp_eis.value(),
            f_high=f_high,
            f_low=f_low,
            amp=amp_mv / 1000.0,
            pts_per_decade=self.sp_pts_dec.value(),
            qt=qt,
            cp_time_limit=cp_limit,
            cp_interval=cp_interval,
            capacity_mah=cap_mah,
            folder=folder or r"C:\chi\data",
        )
        return p, []

    def _collect_cv_params(self):
        errors = []
        upper, e = self._parse_float(self.ed_upper.text(), "上限电位 (V)", required=True)
        if e: errors.append(e)
        lower, e = self._parse_float(self.ed_lower.text(), "下限电位 (V)", required=True)
        if e: errors.append(e)

        is_chi = self.instrument == "chi"
        from_ocp = self.sw_from_ocp.isChecked()
        # M2: 东华开启从开路开始时忽略自定义起始电位；A2: 东华隐藏终止电位，沿用规则默认值
        if not is_chi and from_ocp:
            start = None
        else:
            start, e = self._parse_float(self.ed_cv_start.text(), "起始电位 (V)", required=False, default=None)
            if e: errors.append(e)
        if not is_chi:
            end = None
        else:
            end, e = self._parse_float(self.ed_cv_end.text(), "终止电位 (V)", required=False, default=None)
            if e: errors.append(e)

        qt, e = self._parse_float(self.ed_cv_qt.text(), "静置时间 qt (s)", required=True)
        if e: errors.append(e)
        si_mv, e = self._parse_float(self.ed_cv_si_mv.text(), "电位间隔 (mV)", required=True)
        if e: errors.append(e)

        folder = self.ed_folder.path()
        if is_chi and not folder:
            errors.append("请填写必填项：保存文件夹（用于 CHI 宏的 folder: 行）。")

        rates_cycles = []
        for idx, (r_txt, c_txt) in enumerate(self._get_cv_rows_raw(), start=1):
            if not r_txt and not c_txt:
                continue
            try:
                rate_mv = float(r_txt)
                if not math.isfinite(rate_mv):
                    raise ValueError("non-finite")
            except ValueError:
                errors.append(f"CV 表格第 {idx} 行扫速无效：{r_txt!r}。")
                continue
            try:
                cyc = int(c_txt)
            except ValueError:
                errors.append(f"CV 表格第 {idx} 行圈数必须为整数：{c_txt!r}。")
                continue
            rates_cycles.append((rate_mv / 1000.0, cyc))

        if errors:
            return None, errors

        p = CVParams(
            cell_type=self.cell_type(),
            upper=upper,
            lower=lower,
            start=start,
            end=end,
            rates_cycles=rates_cycles,
            from_ocp=from_ocp,
            qt=qt,
            sample_interval=si_mv / 1000.0,
            folder=folder or r"C:\chi\data",
        )
        return p, []

    # ---------- 检查并预览
    def check_and_preview(self) -> bool:
        self.banner.hide()
        self.warn_banner.hide()
        is_chi = self.instrument == "chi"
        is_cv = self.experiment_type() == "cv"

        if is_cv:
            params, parse_errs = self._collect_cv_params()
        else:
            params, parse_errs = self._collect_insitu_params()

        if parse_errs:
            self._invalidate_preview()
            Msg.warn(self, "参数填写有误：\n" + "\n".join(f"• {x}" for x in parse_errs), "参数检查未通过")
            return False

        warns = []
        if is_cv:
            errors = chi_macro.validate_chi_cv(params) if is_chi else validate_cv(params)
        else:
            errors = chi_macro.validate_chi_insitu(params) if is_chi else validate_insitu(params)
            warns = insitu_warnings(params)

        if errors:
            self._invalidate_preview()
            Msg.warn(self, "参数检查未通过：\n" + "\n".join(f"• {x}" for x in errors), "参数检查未通过")
            return False

        try:
            if is_cv:
                steps = build_cv_steps(params)
                rendered = (
                    chi_macro.render_cv(steps, params).encode("ascii")
                    if is_chi else donghua_xml.render_cv_xml(steps, params)
                )
            else:
                steps = build_insitu_steps(params)
                rendered = (
                    chi_macro.render_insitu(steps, params).encode("ascii")
                    if is_chi else donghua_xml.render_insitu_xml(steps, params)
                )
        except Exception as e:
            self._invalidate_preview()
            Msg.error(self, f"生成方法失败：{e}")
            return False

        self._rendered_bytes = rendered
        self._last_steps = steps
        self._last_params = params

        n_split = cp_split_count(params) if (is_chi and not is_cv) else 1
        self._populate_preview_table(steps, params, n_split=n_split)

        # M1: 原位 EIS 预览中固定给出黄色非阻断恒流时间提示
        banner_notes = []
        if not is_cv:
            note = "辰华单步恒流最长 100000 s（27.8 h）；超时将按时间结束，后续 EIS 会把电池强行拉到目标电位。"
            if params.capacity_mah is None:
                note += " 建议填写容量，用于估算并自动拆分。"
            if is_chi or params.capacity_mah is None:
                banner_notes.append(note)
            if is_chi and n_split > 1:
                banner_notes.append(
                    f"已按容量自动拆分：每个恒流步拆成 {n_split} 段（第 2 段起文件名加 _2…_{n_split} 后缀）。"
                )
        banner_notes.extend(warns)

        if banner_notes:
            self.warn_banner.show_message("<b>注意：</b>" + "<br>".join(banner_notes), "warn")

        # 汇总行（G7: 原位 EIS 显示建议“初始段数”）
        if is_cv:
            n_cv = sum(1 for s in steps if s.kind == "cv")
            summary = f"预览就绪：共 {len(steps)} 步（{n_cv} 个扫速）"
        else:
            n_eis = sum(1 for s in steps if s.kind == "eis")
            n_cp = sum(1 for s in steps if s.kind == "cp")
            summary = f"预览就绪：共 {len(steps)} 步（{n_eis} 次 EIS，{n_cp} 次恒流）"
            if is_chi and n_split > 1:
                summary += f"；每个恒流步拆成 {n_split} 段"
            if params.capacity_mah is not None:
                est = estimate_max_cp_time(params.capacity_mah, params.current)
                summary += f"；单段完整充放电预估最长 {est:.0f} s（{est / 3600:.2f} h）"
            summary += f"；导入数据时『初始段数』应填 {initial_eis_count(params)}"
        self.lb_summary.setText(summary)
        self.bt_save.setEnabled(True)

        self._save_state(self._state_key())
        self.status.emit(f"方法生成器：{summary}")
        return True

    def _populate_preview_table(self, steps, params, n_split: int = 1):
        is_chi = self.instrument == "chi"
        self.tbl_preview.setRowCount(len(steps))
        self.tbl_preview.setColumnHidden(3, not is_chi)

        for row, st in enumerate(steps):
            if st.kind == "eis":
                kind_txt = "开路EIS" if st.target is None else "EIS"
                volt_txt = "OCP" if st.target is None else f"{fmt_num(st.target)} V"
                desc = f"{fmt_num(params.f_high)}→{fmt_num(params.f_low)} Hz, 振幅 {fmt_num(params.amp * 1000)} mV"
                if params.qt:
                    desc += f", 静置 {fmt_num(params.qt)} s"
            elif st.kind == "cp":
                kind_txt = "恒流充电" if st.direction == "C" else "恒流放电"
                volt_txt = f"{fmt_num(st.target)} V"
                cmp_sym = "≥" if st.direction == "C" else "≤"
                phase_tag = "化成 · " if st.phase == "formation" else ""
                desc = f"{phase_tag}{fmt_num(params.current * 1000)} mA，截止 {cmp_sym} {fmt_num(st.target)} V"
                if is_chi and n_split > 1:
                    desc += f"（拆成 {n_split} 段）"
            elif st.kind == "lsv":
                kind_txt = "LSV"
                volt_txt = f"OCP → {fmt_num(st.target)} V"
                rate_mv = fmt_num(st.extra["v"] * 1000)
                desc = (
                    f"预扫描至起始电位，扫速 {rate_mv} mV/s"
                    if is_chi else f"随首个 CV 从开路起扫至 {fmt_num(st.target)} V"
                )
            else:  # cv
                kind_txt = "CV"
                volt_txt = f"{fmt_num(st.extra['el'])}–{fmt_num(st.extra['eh'])} V"
                rate_mv = fmt_num(st.extra["v"] * 1000)
                cyc = st.extra["cycles"]
                desc = f"扫速 {rate_mv} mV/s，{cyc} 圈"
                if is_chi:
                    desc += f"（cl={st.extra['cl']}）"

            vals = [str(row + 1), kind_txt, volt_txt, st.filename, desc]
            for col, text in enumerate(vals):
                item = QtWidgets.QTableWidgetItem(text)
                if col in (0, 2):
                    item.setTextAlignment(Qt.AlignCenter)
                self.tbl_preview.setItem(row, col, item)

    # ---------- 保存
    def save_to_file(self, dest_path) -> Path:
        """将当前已预览的方法字节原样写入 dest_path（保证不引入额外 \\r\\r\\n）。"""
        if self._rendered_bytes is None:
            raise RuntimeError("请先点击“检查并预览”再保存。")
        dest = Path(dest_path)
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(self._rendered_bytes)
        self._last_saved = str(dest)
        self.settings.setValue("method/last_save_dir", str(dest.parent))
        self.status.emit(f"方法已保存：{dest.name}")
        self.notify.emit("方法已保存", f"已保存到 {dest.name}", True)
        self.banner.show_message(
            f"<b>方法已保存</b>：{dest}",
            "success",
            [("打开所在文件夹", lambda: reveal_in_explorer(self._last_saved))],
        )
        return dest

    def save(self):
        if self._rendered_bytes is None:
            return Msg.warn(self, "参数已变更或尚未预览，请先点击“检查并预览”。")
        is_chi = self.instrument == "chi"
        ext = ".mcr" if is_chi else ".xml"
        filt = "辰华宏脚本 (*.mcr);;所有文件 (*.*)" if is_chi else "东华方法文件 (*.xml);;所有文件 (*.*)"
        default_name = f"{self.experiment_type()}_{self.cell_type().value}{ext}"
        start_dir = self.settings.value("method/last_save_dir", "") or os.getcwd()
        p, _ = QtWidgets.QFileDialog.getSaveFileName(
            self, "保存方法文件", os.path.join(start_dir, default_name), filt
        )
        if not p:
            return None
        try:
            return self.save_to_file(p)
        except Exception as e:
            Msg.error(self, f"保存方法文件失败：{e}")
            return None
