# -*- coding: utf-8 -*-
"""电池测试的方法生成器：按参数生成新威 BTS 工步文件（.xml）或蓝电 LANDProc 方案（.json）。"""
import json
import math
import os
from pathlib import Path

from PyQt5 import QtCore, QtWidgets
from PyQt5.QtCore import Qt

from ...core.methods import battery
from ...core.methods.battery import BatteryParams, SpecError
from ...core.methods.neware_xml import num, one_c_mA
from ..widgets import Banner, Card, Msg, Page, button, hline, muted, reveal_in_explorer

PROGRAM_HINTS = {
    "cycle": "先用小倍率化成几圈，再用循环倍率长循环。",
    "rate": "几个倍率依次各循环若干圈；常在最后回到第一个倍率，看容量能不能恢复。",
    "gitt": "恒流脉冲 + 长时间弛豫，一直做到截止电压（勾选“两个方向都测”时再反方向做一遍）；"
            "用“充放电分析 → GITT”算扩散系数。",
}
FIRST_HINTS = {
    "discharge": "先放电（嵌锂）到下限，再充电到上限。石墨等负极半电池常用 0.01–2.0 V。",
    "charge": "先充电到上限，再放电到下限。正极半电池（如 3.0–4.3 V）和全电池用这个。",
}
IMPORT_HINTS = {
    "neware": "生成的是新威 BTS 客户端的工步文件：在 BTS 里打开 / 导入这个文件，逐步核对电流、截止条件和循环后再启动通道。",
    "land": "生成的是 LANDProc 能导入的 .json：在 LANDProc 里用“Json 导入”打开，核对后另存为 .spi 再用。"
            "倍率工步的电流由启动通道时填写的活性物质质量和比容量换算。",
}


def _dspin(lo, hi, val, dec=2, suffix="", step=None):
    w = QtWidgets.QDoubleSpinBox()
    w.setRange(lo, hi)
    w.setDecimals(dec)
    w.setValue(val)
    if suffix:
        w.setSuffix(" " + suffix)
    if step:
        w.setSingleStep(step)
    w.setKeyboardTracking(False)
    return w


def _ispin(lo, hi, val, suffix=""):
    w = QtWidgets.QSpinBox()
    w.setRange(lo, hi)
    w.setValue(val)
    if suffix:
        w.setSuffix(" " + suffix)
    w.setKeyboardTracking(False)
    return w


def _opt_float(text):
    t = text.strip()
    if not t:
        return None
    v = float(t)
    if not math.isfinite(v):
        raise ValueError(f"{t!r} 不是有限的数字")
    return v


class BatteryMethodPage(Page):
    def __init__(self, settings, instrument="land"):
        super().__init__(
            "方法生成器",
            "按电池类型和倍率、圈数等参数生成充放电测试程序：新威 BTS 工步文件（.xml）或蓝电 LANDProc 方案（.json），"
            "先预览每一步再保存。",
        )
        self.settings = settings
        self.instrument = "neware" if instrument == "neware" else "land"
        self._program = None            # 最近一次预览的结果（BatteryProgram）
        self._last_saved = None
        self._loading = False

        self.banner = Banner()
        self.body.addWidget(self.banner)

        # ---------------- 1. 程序与电池类型
        c1 = Card("1. 测试程序与电池类型")
        self.lb_output = QtWidgets.QLabel()
        self.lb_output.setObjectName("InstBadge")
        c1.head.addWidget(self.lb_output)
        self.grp_prog = QtWidgets.QButtonGroup(self)
        row = QtWidgets.QHBoxLayout()
        row.setSpacing(18)
        row.addWidget(QtWidgets.QLabel("测试程序："))
        self.rb_prog = {}
        for key, text in battery.PROGRAMS.items():
            rb = QtWidgets.QRadioButton(text)
            self.grp_prog.addButton(rb)
            self.rb_prog[key] = rb
            row.addWidget(rb)
        row.addStretch(1)
        c1.add(row)
        self.grp_first = QtWidgets.QButtonGroup(self)
        row = QtWidgets.QHBoxLayout()
        row.setSpacing(18)
        row.addWidget(QtWidgets.QLabel("电池类型："))
        self.rb_first = {}
        for key, text in battery.FIRST_LABELS.items():
            rb = QtWidgets.QRadioButton(text)
            self.grp_first.addButton(rb)
            self.rb_first[key] = rb
            row.addWidget(rb)
        row.addStretch(1)
        c1.add(row)
        self.lb_desc = muted("")
        c1.add(self.lb_desc)
        self.body.addWidget(c1)

        # ---------------- 2. 参数
        c2 = Card("2. 参数")
        form = QtWidgets.QFormLayout()
        form.setHorizontalSpacing(14)
        form.setVerticalSpacing(8)
        form.setLabelAlignment(Qt.AlignRight | Qt.AlignVCenter)

        def pair(a, la, b, lb):
            r = QtWidgets.QHBoxLayout()
            r.setSpacing(10)
            r.addWidget(QtWidgets.QLabel(la))
            r.addWidget(a, 1)
            r.addSpacing(8)
            r.addWidget(QtWidgets.QLabel(lb))
            r.addWidget(b, 1)
            return r

        self.sp_vlow = _dspin(-5, 10, 0.01, 3, "V", 0.01)
        self.sp_vhigh = _dspin(-5, 10, 2.0, 3, "V", 0.1)
        form.addRow("电压窗口", pair(self.sp_vlow, "下限", self.sp_vhigh, "上限"))
        self.ed_mass = QtWidgets.QLineEdit()
        self.ed_mass.setPlaceholderText("例如 1.20")
        self.ed_cap = QtWidgets.QLineEdit()
        self.ed_cap.setPlaceholderText("例如 372")
        form.addRow("活性物质", pair(self.ed_mass, "质量 (mg)", self.ed_cap, "标称比容量 (mAh/g)"))
        self.lb_c1 = muted("")
        form.addRow("", self.lb_c1)
        self.ed_name = QtWidgets.QLineEdit()
        form.addRow("名称", self.ed_name)
        self.sp_record = _dspin(0.1, 3600, 30, 1, "s", 10)
        form.addRow("记录间隔", self.sp_record)
        self.ed_plow = QtWidgets.QLineEdit()
        self.ed_phigh = QtWidgets.QLineEdit()
        form.addRow("保护电压 (V)", pair(self.ed_plow, "下限", self.ed_phigh, "上限"))
        self.sp_rest_start = _dspin(0.1, 100000, 3, 1, "min", 1)
        self.sp_rest = _dspin(1, 36000, 10, 0, "s", 5)
        form.addRow("静置", pair(self.sp_rest_start, "开始前", self.sp_rest, "充放之间"))
        c2.add(form)
        c2.add(hline())

        self.chk_split = QtWidgets.QCheckBox("充、放电用不同倍率（如低倍率充、高倍率放）")
        self.chk_split.setToolTip("默认充、放电同一倍率。勾选后充电、放电的倍率分开填。")
        c2.add(self.chk_split)
        self.stack = QtWidgets.QStackedWidget()
        self.stack.addWidget(self._build_cycle_panel())
        self.stack.addWidget(self._build_rate_panel())
        self.stack.addWidget(self._build_gitt_panel())
        c2.add(self.stack)
        self.body.addWidget(c2)

        # ---------------- 3. 预览与保存
        c3 = Card("3. 检查、预览与保存")
        self.warn_banner = Banner(closable=False)
        c3.add(self.warn_banner)
        act = QtWidgets.QHBoxLayout()
        act.setSpacing(10)
        self.bt_preview = button("检查并预览", "accent-outline", on_click=self.check_and_preview, min_width=130)
        self.bt_save = button("保存…", "primary", on_click=self.save, min_width=120)
        self.bt_save.setEnabled(False)
        self.lb_summary = muted("填好参数后点“检查并预览”")
        act.addWidget(self.bt_preview)
        act.addWidget(self.bt_save)
        act.addSpacing(6)
        act.addWidget(self.lb_summary, 1)
        c3.add(act)
        self.tbl = QtWidgets.QTableWidget(0, 5)
        self.tbl.setHorizontalHeaderLabels(["步", "工步", "倍率（电流）", "结束条件", "说明"])
        self.tbl.setEditTriggers(QtWidgets.QAbstractItemView.NoEditTriggers)
        self.tbl.setSelectionBehavior(QtWidgets.QAbstractItemView.SelectRows)
        self.tbl.setAlternatingRowColors(True)
        self.tbl.verticalHeader().setVisible(False)
        self.tbl.setMinimumHeight(240)
        hh = self.tbl.horizontalHeader()
        for k in range(4):
            hh.setSectionResizeMode(k, QtWidgets.QHeaderView.ResizeToContents)
        hh.setSectionResizeMode(4, QtWidgets.QHeaderView.Stretch)
        c3.add(self.tbl, 1)
        self.lb_note = muted("")
        c3.add(self.lb_note)
        self.body.addWidget(c3, 1)

        self._load_state()
        self._apply_split()
        self.chk_split.toggled.connect(self._on_split)
        self.grp_prog.buttonToggled.connect(self._on_choice)
        self.grp_first.buttonToggled.connect(self._on_choice)
        for w in self._inputs():
            sig = (w.valueChanged if isinstance(w, (QtWidgets.QAbstractSpinBox,)) else
                   w.toggled if isinstance(w, QtWidgets.QAbstractButton) else w.textChanged)
            sig.connect(self._invalidate)
        self._sync()

    # ---------------- 各程序的参数
    def _panel(self):
        w = QtWidgets.QWidget()
        f = QtWidgets.QFormLayout(w)
        f.setContentsMargins(0, 4, 0, 0)
        f.setHorizontalSpacing(14)
        f.setVerticalSpacing(8)
        f.setLabelAlignment(Qt.AlignRight | Qt.AlignVCenter)
        return w, f

    def _build_cycle_panel(self):
        w, f = self._panel()
        self.sp_form_rate = _dspin(0.001, 100, 0.1, 3, "C", 0.05)
        self.sp_form_rate_chg = _dspin(0.001, 100, 0.1, 3, "C", 0.05)
        self.sp_form_n = _ispin(0, 1000, 3, "圈")
        self.sp_cyc_rate = _dspin(0.001, 100, 0.5, 3, "C", 0.1)
        self.sp_cyc_rate_chg = _dspin(0.001, 100, 0.5, 3, "C", 0.1)
        self.sp_cyc_n = _ispin(1, 65000, 100, "圈")
        f.addRow("化成", self._pair(self._both_sides(self.sp_form_rate_chg, self.sp_form_rate), self.sp_form_n))
        f.addRow("循环", self._pair(self._both_sides(self.sp_cyc_rate_chg, self.sp_cyc_rate), self.sp_cyc_n))
        f.addRow("", muted("化成圈数填 0 就不化成。"))
        return w

    def _build_rate_panel(self):
        w, f = self._panel()
        self.ed_rates = QtWidgets.QLineEdit("0.1, 0.2, 0.5, 1, 2")
        self.ed_rates.setPlaceholderText("逗号隔开，例如 0.1, 0.2, 0.5, 1, 2")
        self.ed_rates_chg = QtWidgets.QLineEdit("0.1, 0.2, 0.5, 1, 2")
        self.ed_rates_chg.setPlaceholderText("和放电倍率一一对应；只填一个数就是固定倍率")
        self.sp_per_rate = _ispin(1, 1000, 5, "圈")
        self.chk_back = QtWidgets.QCheckBox("最后回到第一个倍率再做一遍")
        self.chk_back.setChecked(True)
        self.lb_rates_chg = QtWidgets.QLabel("充电倍率 (C)")
        self.lb_rates = QtWidgets.QLabel("倍率 (C)")
        f.addRow(self.lb_rates_chg, self.ed_rates_chg)
        f.addRow(self.lb_rates, self.ed_rates)
        self.lb_split_rates = muted("充、放电倍率按先后一一对应，个数要一样；某一边只填一个数，表示这一边一直用这个倍率。")
        f.addRow("", self.lb_split_rates)
        f.addRow("每个倍率", self.sp_per_rate)
        f.addRow("", self.chk_back)
        return w

    def _build_gitt_panel(self):
        w, f = self._panel()
        self.sp_g_form_rate = _dspin(0.001, 100, 0.1, 3, "C", 0.05)
        self.sp_g_form_n = _ispin(0, 100, 1, "圈")
        self.sp_pulse_rate = _dspin(0.001, 100, 0.1, 3, "C", 0.05)
        self.sp_pulse = _dspin(0.1, 10000, 30, 1, "min", 5)
        self.sp_relax = _dspin(0.1, 100000, 120, 1, "min", 10)
        self.chk_both = QtWidgets.QCheckBox("两个方向都测（做完一个方向再反方向做一遍）")
        self.chk_both.setChecked(True)
        f.addRow("化成", self._pair(self.sp_g_form_rate, self.sp_g_form_n))
        f.addRow("脉冲", self._pair(self.sp_pulse_rate, self.sp_pulse))
        f.addRow("弛豫", self.sp_relax)
        f.addRow("", self.chk_both)
        self.lb_gitt = muted("")
        f.addRow("", self.lb_gitt)
        return w

    def _both_sides(self, chg, dchg):
        """充电、放电两个倍率框并排；没勾选“不同倍率”时只显示一个。"""
        w = QtWidgets.QWidget()
        r = QtWidgets.QHBoxLayout(w)
        r.setContentsMargins(0, 0, 0, 0)
        r.setSpacing(8)
        lc, ld = QtWidgets.QLabel("充电"), QtWidgets.QLabel("放电")
        for x, stretch in ((lc, 0), (chg, 1), (ld, 0), (dchg, 1)):
            r.addWidget(x, stretch)
        self._split_only = getattr(self, "_split_only", []) + [lc, chg, ld]
        return w

    def _apply_split(self):
        on = self.chk_split.isChecked()
        for w in self._split_only + [self.lb_rates_chg, self.ed_rates_chg, self.lb_split_rates]:
            w.setVisible(on)
        self.lb_rates.setText("放电倍率 (C)" if on else "倍率 (C)")

    def _on_split(self, on):
        if on:                                  # 从“充放电一样”开始改，免得留着以前的旧数
            self.sp_form_rate_chg.setValue(self.sp_form_rate.value())
            self.sp_cyc_rate_chg.setValue(self.sp_cyc_rate.value())
            self.ed_rates_chg.setText(self.ed_rates.text())
        self._apply_split()
        self._invalidate()

    @staticmethod
    def _pair(a, b):
        r = QtWidgets.QHBoxLayout()
        r.setSpacing(10)
        r.addWidget(a, 1)
        r.addWidget(QtWidgets.QLabel("×"))
        r.addWidget(b, 1)
        return r

    def _inputs(self):
        return [self.sp_vlow, self.sp_vhigh, self.ed_mass, self.ed_cap, self.ed_name, self.sp_record,
                self.ed_plow, self.ed_phigh, self.sp_rest_start, self.sp_rest, self.sp_form_rate, self.sp_form_n,
                self.sp_cyc_rate, self.sp_cyc_n, self.ed_rates, self.sp_per_rate, self.chk_back,
                self.sp_g_form_rate, self.sp_g_form_n, self.sp_pulse_rate, self.sp_pulse, self.sp_relax,
                self.chk_both, self.sp_form_rate_chg, self.sp_cyc_rate_chg, self.ed_rates_chg]

    # ---------------- 状态
    def program(self) -> str:
        return next((k for k, rb in self.rb_prog.items() if rb.isChecked()), "cycle")

    def first(self) -> str:
        return next((k for k, rb in self.rb_first.items() if rb.isChecked()), "discharge")

    def set_program(self, key):
        self.rb_prog[key].setChecked(True)

    def set_instrument(self, name):
        self.instrument = "neware" if name == "neware" else "land"
        self._sync()
        self._invalidate()

    def _on_choice(self, _button, checked):
        if checked:
            self._sync()
            self._invalidate()

    def _sync(self, *_):
        land = self.instrument == "land"
        rb = self.rb_prog["gitt"]
        rb.setEnabled(not land)
        rb.setToolTip("蓝电暂不支持：GITT 的脉冲要靠电压跳转条件跳出，蓝电方案的跳转条件还没有样例验证" if land else "")
        if land and rb.isChecked():
            self.rb_prog["cycle"].setChecked(True)
        prog = self.program()
        self.stack.setCurrentIndex(list(battery.PROGRAMS).index(prog))
        self.chk_split.setVisible(prog != "gitt")
        self.lb_output.setText("输出：新威 .xml" if not land else "输出：蓝电 .json")
        self.lb_desc.setText(f"{PROGRAM_HINTS[prog]}{FIRST_HINTS[self.first()]}"
                             + ("　蓝电暂不支持生成 GITT 程序。" if land else ""))
        self.ed_name.setPlaceholderText("方案名（LANDProc 里显示）" if land else "条码（BTS 里的 PN，可空）")
        self.lb_note.setText(IMPORT_HINTS[self.instrument])
        self._update_hints()

    def _update_hints(self):
        try:
            mass, cap = _opt_float(self.ed_mass.text()), _opt_float(self.ed_cap.text())
        except ValueError:
            mass = cap = None
        c1 = one_c_mA(mass, cap)
        if self.instrument == "land":
            self.lb_c1.setText("蓝电在启动通道时填写质量和比容量，这里可以不填。"
                               + (f"按这里的值，1C = {num(c1, 4)} mA。" if c1 else ""))
        else:
            self.lb_c1.setText(f"新威按 质量 × 比容量 × 倍率 算电流写进文件：1C = {num(c1, 4)} mA。" if c1 else
                               "新威要按 质量 × 比容量 × 倍率 算电流写进文件，两项都要填。")
        lo, up = BatteryParams(v_low=self.sp_vlow.value(), v_high=self.sp_vhigh.value()).protect()
        self.ed_plow.setPlaceholderText(f"不填为 {num(lo)}")
        self.ed_phigh.setPlaceholderText(f"不填为 {num(up)}")
        n = battery.gitt_pulse_count(BatteryParams(pulse_rate=self.sp_pulse_rate.value(),
                                                   pulse_s=self.sp_pulse.value() * 60))
        self.lb_gitt.setText(f"按标称容量，每个方向约 {n} 个脉冲。脉冲只设时长，到截止电压由跳转条件跳出。")

    def _invalidate(self, *_):
        self._program = None
        self.bt_save.setEnabled(False)
        self.tbl.setRowCount(0)
        self.warn_banner.hide()
        self.lb_summary.setText("参数改过了，请重新“检查并预览”")
        self._update_hints()
        self._save_state()

    def params(self) -> BatteryParams:
        """界面 → 参数。数字填错时抛 ValueError。"""
        def opt(ed, what):
            try:
                return _opt_float(ed.text())
            except ValueError:
                raise ValueError(f"{what}要填数字：{ed.text()!r}") from None
        def rate_list(ed):
            out = []
            for t in ed.text().replace("，", ",").split(","):
                if t.strip():
                    try:
                        out.append(float(t.strip().rstrip("Cc")))
                    except ValueError:
                        raise ValueError(f"倍率要填数字：{t.strip()!r}") from None
            return out
        split = self.chk_split.isChecked() and self.program() != "gitt"
        is_rate = self.program() == "rate"
        rates = rate_list(self.ed_rates) if is_rate else []
        rates_chg = rate_list(self.ed_rates_chg) if is_rate and split else []
        gitt = self.program() == "gitt"
        return BatteryParams(
            program=self.program(), first=self.first(),
            v_low=self.sp_vlow.value(), v_high=self.sp_vhigh.value(),
            mass_mg=opt(self.ed_mass, "活性物质质量"), spec_cap=opt(self.ed_cap, "标称比容量"),
            name=self.ed_name.text().strip(), record_s=self.sp_record.value(),
            protect_low=opt(self.ed_plow, "保护电压下限"), protect_high=opt(self.ed_phigh, "保护电压上限"),
            rest_start_s=self.sp_rest_start.value() * 60, rest_s=self.sp_rest.value(),
            form_rate=(self.sp_g_form_rate if gitt else self.sp_form_rate).value(),
            form_cycles=self.sp_form_n.value(), cycle_rate=self.sp_cyc_rate.value(),
            cycle_count=self.sp_cyc_n.value(), rates=rates, per_rate=self.sp_per_rate.value(),
            back_to_first=self.chk_back.isChecked(), gitt_form_cycles=self.sp_g_form_n.value(),
            pulse_rate=self.sp_pulse_rate.value(), pulse_s=self.sp_pulse.value() * 60,
            relax_s=self.sp_relax.value() * 60, gitt_both=self.chk_both.isChecked(),
            split_rates=split, form_rate_chg=self.sp_form_rate_chg.value(),
            cycle_rate_chg=self.sp_cyc_rate_chg.value(), rates_chg=rates_chg)

    def _save_state(self):
        if self._loading:
            return
        st = {"program": self.program(), "first": self.first(), "rates": self.ed_rates.text(),
              "mass": self.ed_mass.text(), "cap": self.ed_cap.text(), "name": self.ed_name.text(),
              "plow": self.ed_plow.text(), "phigh": self.ed_phigh.text(),
              "back": self.chk_back.isChecked(), "both": self.chk_both.isChecked(),
              "split": self.chk_split.isChecked(), "rates_chg": self.ed_rates_chg.text()}
        for k in ("sp_vlow", "sp_vhigh", "sp_record", "sp_rest_start", "sp_rest", "sp_form_rate", "sp_form_n",
                  "sp_cyc_rate", "sp_cyc_n", "sp_per_rate", "sp_g_form_rate", "sp_g_form_n", "sp_pulse_rate",
                  "sp_pulse", "sp_relax", "sp_form_rate_chg", "sp_cyc_rate_chg"):
            st[k] = getattr(self, k).value()
        self.settings.setValue("bmethod/state", json.dumps(st, ensure_ascii=False))

    def _load_state(self):
        self._loading = True
        try:
            st = json.loads(self.settings.value("bmethod/state", "") or "{}")
        except ValueError:
            st = {}
        self.rb_prog.get(st.get("program"), self.rb_prog["cycle"]).setChecked(True)
        self.rb_first.get(st.get("first"), self.rb_first["discharge"]).setChecked(True)
        for k, ed in (("rates", self.ed_rates), ("rates_chg", self.ed_rates_chg), ("mass", self.ed_mass), ("cap", self.ed_cap),
                      ("name", self.ed_name), ("plow", self.ed_plow), ("phigh", self.ed_phigh)):
            if k in st:
                ed.setText(str(st[k]))
        self.chk_back.setChecked(bool(st.get("back", True)))
        self.chk_both.setChecked(bool(st.get("both", True)))
        self.chk_split.setChecked(bool(st.get("split", False)))
        for k, v in st.items():
            if k.startswith("sp_") and hasattr(self, k):
                getattr(self, k).setValue(v)
        self._loading = False

    # ---------------- 预览、保存
    def check_and_preview(self) -> bool:
        self.banner.hide()
        self.warn_banner.hide()
        try:
            p = self.params()
            prog = battery.generate(p, self.instrument)
        except (ValueError, OverflowError, SpecError) as e:
            self._invalidate()
            Msg.warn(self, "参数填写有误：\n" + "\n".join(f"• {x}" for x in str(e).splitlines()), "参数检查未通过")
            return False
        self._program = prog
        self.tbl.setRowCount(len(prog.rows))
        for r, row in enumerate(prog.rows):
            for c, v in enumerate(row):
                it = QtWidgets.QTableWidgetItem(str(v))
                if c == 0:
                    it.setTextAlignment(Qt.AlignCenter)
                self.tbl.setItem(r, c, it)
        self.lb_summary.setText(prog.summary)
        if prog.warnings:
            self.warn_banner.show_message("<br>".join(f"• {w}" for w in prog.warnings), "warn")
        self.bt_save.setEnabled(True)
        self.status.emit("方法生成器：预览完成")
        return True

    def default_name(self) -> str:
        p = self.program()
        tag = {"cycle": "化成循环", "rate": "倍率", "gitt": "GITT"}[p]
        name = self.ed_name.text().strip()
        base = f"{name}_{tag}" if name else tag
        for ch in '\\/:*?"<>|':
            base = base.replace(ch, "_")
        return base + (self._program.ext if self._program else ".xml")

    def save_to_file(self, dest_path) -> Path:
        if self._program is None:
            raise RuntimeError("请先点“检查并预览”再保存。")
        dest = Path(dest_path)
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(self._program.data)
        self._last_saved = str(dest)
        self.settings.setValue("bmethod/last_save_dir", str(dest.parent))
        self.status.emit(f"测试程序已保存：{dest.name}")
        self.notify.emit("测试程序已保存", f"已保存到 {dest.name}", True)
        self.banner.show_message(f"<b>测试程序已保存</b>：{dest}<br>{IMPORT_HINTS[self.instrument]}", "success",
                                 [("打开所在文件夹", lambda: reveal_in_explorer(self._last_saved))])
        return dest

    def save(self):
        if self._program is None:
            return Msg.warn(self, "参数改过了或还没有预览，请先点“检查并预览”。")
        filt = ("新威工步文件 (*.xml);;所有文件 (*.*)" if self.instrument == "neware"
                else "LANDProc 方案 JSON (*.json);;所有文件 (*.*)")
        start = self.settings.value("bmethod/last_save_dir", "") or os.getcwd()
        p, _ = QtWidgets.QFileDialog.getSaveFileName(self, "保存测试程序", os.path.join(start, self.default_name()), filt)
        if not p:
            return None
        try:
            return self.save_to_file(p)
        except Exception as e:
            Msg.error(self, f"保存失败：{e}")
            return None
