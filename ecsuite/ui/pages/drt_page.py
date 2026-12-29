# -*- coding: utf-8 -*-
"""DRT 分析页（原 DRT_Batch 的全部功能 + 与原位 EIS 分段的联动）。"""
import json
import os
from dataclasses import asdict

from PyQt5 import QtCore, QtGui, QtWidgets
from PyQt5.QtCore import Qt

from ...core.drt_options import (DISCRETIZATIONS, DATA_USED, INDUCTANCE, DERIVATIVES,
                                 LAMBDA_METHODS, RBF_SHAPES, TAU_GRIDS, TAU_GRID_LABELS, DRTParams)
from ...core.drt_files import MANIFEST_NAME, list_input_files, default_zip_path
from ..widgets import (Page, Card, PathEdit, Switch, Banner, LogView, log_card,
                       button, set_kind, muted, Msg, reveal_in_explorer)
from ..workers import FuncWorker

EXT_CHOICES = {"txt 和 csv": (".txt", ".csv"), "仅 txt": (".txt",), "仅 csv": (".csv",)}
GROUPS = ("initial", "charge", "discharge")


def make_example_text():
    """生成一条模拟 EIS 谱（R0 + 两个 ZARC），格式与输入要求完全一致。"""
    import math
    lines = []
    n = 61
    for i in range(n):
        f = 10 ** (5 - 6 * i / (n - 1))            # 100 kHz → 0.1 Hz，高频到低频
        w = 2 * math.pi * f
        z = 2.5 + 30 / (1 + (1j * w * 2e-4) ** 0.85) + 60 / (1 + (1j * w * 0.5) ** 0.80)
        lines.append(f"{f:.6g}\t{z.real:.6g}\t{z.imag:.6g}")
    return "\n".join(lines) + "\n"


class FormatDialog(QtWidgets.QDialog):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("输入数据格式示例")
        self.resize(580, 580)
        self.text = make_example_text()
        lay = QtWidgets.QVBoxLayout(self)
        lay.setContentsMargins(18, 16, 18, 16)
        lay.setSpacing(10)

        info = QtWidgets.QLabel(
            "<b>每个文件是一条 EIS 谱</b>，一个文件夹里可以放很多个文件，程序会逐个处理。<br><br>"
            "<b>三列数据，没有表头：</b>"
            "<table cellspacing='0' cellpadding='3' style='margin-left:8px'>"
            "<tr><td>第 1 列</td><td>频率 <i>f</i></td><td>单位 Hz</td></tr>"
            "<tr><td>第 2 列</td><td>实部 <i>Z'</i></td><td>单位 Ω</td></tr>"
            "<tr><td>第 3 列</td><td>虚部 <i>Z''</i></td><td>单位 Ω，<b>保留原始符号</b>"
            "（容抗部分是负数，不要改成 −<i>Z''</i>）</td></tr></table><br>"
            "<b>分隔符：</b>.txt 用 Tab 或空格，.csv 用逗号。<br>"
            "<b>文件名</b>会成为结果的名字，例如 <code>0.0328.txt</code> → "
            "<code>0.0328_DRT.txt</code>、<code>0.0328_DRT.png</code>。<br>"
            "<b>原位 EIS 数据</b>不用手工整理：在“原位 EIS 分段”页点“拆分并送入 DRT 页面”即可。")
        info.setWordWrap(True)
        info.setTextFormat(Qt.RichText)
        lay.addWidget(info)

        lay.addWidget(QtWidgets.QLabel("示例（前 12 行，完整示例共 61 行，100 kHz → 0.1 Hz）："))
        view = QtWidgets.QPlainTextEdit()
        view.setObjectName("Log")
        view.setReadOnly(True)
        cols = [l.split("\t") for l in self.text.splitlines()[:12]]
        view.setPlainText("\n".join(f"{a:<12}{b:<12}{c}" for a, b, c in cols) + "\n…")
        lay.addWidget(view, 1)

        row = QtWidgets.QHBoxLayout()
        row.addWidget(button("保存示例文件…", tip="保存一份完整的示例 .txt，可以放进一个文件夹里试跑",
                             on_click=self._save))
        row.addStretch(1)
        row.addWidget(button("关闭", "primary", on_click=self.accept))
        lay.addLayout(row)

    def _save(self):
        p, _ = QtWidgets.QFileDialog.getSaveFileName(
            self, "保存示例文件", os.path.join(os.path.expanduser("~"), "example_EIS.txt"), "文本文件 (*.txt)")
        if not p:
            return
        if not p.lower().endswith(".txt"):
            p += ".txt"
        with open(p, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(self.text)
        Msg.info(self, f"示例文件已保存到：\n{p}", "已保存")


class DRTPage(Page):
    back_to_eis = QtCore.pyqtSignal()
    params_changed = QtCore.pyqtSignal()

    def __init__(self, settings):
        super().__init__("DRT 分析",
                         "基于 pyDRTtools 的弛豫时间分布批量处理：选择（或拖入）数据文件夹 → 设置参数 → 导出结果压缩包。")
        self.settings = settings
        self.core = None
        self.worker = None
        self.last_zip = None
        self._zip_user_set = False
        self._manifest = None
        self._from_eis_link = False
        self._pending_link_state = None
        self.setAcceptDrops(True)

        self.link_banner = Banner()
        self.link_banner.closed.connect(lambda: None)
        self.body.addWidget(self.link_banner)
        self.banner = Banner()
        self.body.addWidget(self.banner)

        # ① 输入
        card = Card("① 数据文件夹", "可直接把文件夹拖进窗口")
        row = QtWidgets.QHBoxLayout(); row.setSpacing(10)
        self.ed_in = PathEdit("dir", placeholder="每个文件三列：频率 f/Hz,  Z'/Ω,  Z''/Ω（无表头）")
        self.ed_in.textChanged.connect(self._on_input_changed)
        row.addWidget(self.ed_in, 1)
        row.addWidget(button("选择文件夹…", on_click=self._pick_input, min_width=96))
        card.add(row)
        row = QtWidgets.QHBoxLayout(); row.setSpacing(10)
        self.cb_ext = QtWidgets.QComboBox()
        self.cb_ext.addItems(EXT_CHOICES.keys())
        self.cb_ext.setFixedWidth(120)
        self.cb_ext.currentIndexChanged.connect(self._on_input_changed)
        self.sw_rec = Switch("包含子文件夹", False)
        self.sw_rec.toggled.connect(self._on_input_changed)
        self.lb_count = QtWidgets.QLabel("尚未选择")
        row.addWidget(QtWidgets.QLabel("文件类型"))
        row.addWidget(self.cb_ext)
        row.addSpacing(8)
        row.addWidget(self.sw_rec)
        row.addSpacing(8)
        row.addWidget(self.lb_count, 1)
        row.addWidget(button("数据格式示例", "link", on_click=lambda: FormatDialog(self).exec_()))
        card.add(row)
        # 联动时的分组筛选
        self.group_row = QtWidgets.QWidget()
        gl = QtWidgets.QHBoxLayout(self.group_row); gl.setContentsMargins(0, 0, 0, 0); gl.setSpacing(16)
        gl.addWidget(QtWidgets.QLabel("处理分组"))
        self.ck_groups = {}
        for g in GROUPS:
            ck = QtWidgets.QCheckBox(g)
            ck.setChecked(True)
            ck.toggled.connect(self._on_input_changed)
            self.ck_groups[g] = ck
            gl.addWidget(ck)
        gl.addStretch(1)
        self.group_row.hide()
        card.add(self.group_row)
        self.body.addWidget(card)

        # ② 参数
        card = Card("② 参数")
        d = DRTParams()
        self.cb_disc = self._combo(DISCRETIZATIONS, d.discretization)
        self.cb_data = self._combo(DATA_USED, d.data_used)
        self.cb_ind = self._combo(INDUCTANCE, INDUCTANCE[d.induct_idx])
        self.cb_der = self._combo(DERIVATIVES, d.derivative)
        self.cb_lam = self._combo(LAMBDA_METHODS, d.param_select)
        self.ed_lam = QtWidgets.QLineEdit(str(d.lambda_reg))
        self.ed_lam.setValidator(QtGui.QDoubleValidator(0.0, 1e12, 12))
        self.cb_shape = self._combo(RBF_SHAPES, d.rbf_shape)
        self.cb_tau = QtWidgets.QComboBox()
        for k in TAU_GRIDS:
            self.cb_tau.addItem(TAU_GRID_LABELS[k], k)
        self.cb_tau.setToolTip("计算时基函数中心放在哪些 τ 上，不改变 τ 轴的含义。\n"
                               "默认网格能覆盖到最高频对应的过程；旧版网格在高频端少约 0.8 个数量级，\n"
                               "只在要和 v1.10.0 及以前算的结果比较时选。同一批数据请用同一种。")
        self.ed_fwhm = QtWidgets.QLineEdit(str(d.fwhm))
        self.ed_fwhm.setValidator(QtGui.QDoubleValidator(0.0, 1e6, 8))
        self.cb_lam.currentTextChanged.connect(lambda t: self.ed_lam.setEnabled(t == "custom"))
        grid = QtWidgets.QGridLayout(); grid.setHorizontalSpacing(12); grid.setVerticalSpacing(8)
        fields = [("离散方法 (Discretization)", self.cb_disc), ("使用数据 (Data used)", self.cb_data),
                  ("电感处理 (Inductance)", self.cb_ind), ("正则化导数 (Derivative)", self.cb_der),
                  ("λ 选择方法", self.cb_lam), ("λ 数值（custom 时使用）", self.ed_lam),
                  ("RBF 形状控制", self.cb_shape), ("FWHM / 形状系数", self.ed_fwhm),
                  ("τ 网格", self.cb_tau)]
        for i, (label, w) in enumerate(fields):
            r, c = divmod(i, 2)
            grid.addWidget(QtWidgets.QLabel(label), r, c * 3)
            grid.addWidget(w, r, c * 3 + 1)
            w.setMinimumWidth(190)
        grid.setColumnMinimumWidth(2, 20)
        grid.setColumnStretch(1, 1); grid.setColumnStretch(4, 1)
        card.add(grid)
        card.head.addWidget(button("恢复默认参数", "ghost", on_click=self._reset_params))
        self.body.addWidget(card)
        for w in (self.cb_disc, self.cb_data, self.cb_ind, self.cb_der, self.cb_lam, self.cb_shape,
                  self.cb_tau):
            w.currentIndexChanged.connect(lambda *_: self.params_changed.emit())
        for w in (self.ed_lam, self.ed_fwhm):
            w.textChanged.connect(lambda *_: self.params_changed.emit())

        # ③ 输出
        card = Card("③ 导出压缩包")
        row = QtWidgets.QHBoxLayout(); row.setSpacing(10)
        self.ed_zip = QtWidgets.QLineEdit()
        self.ed_zip.textEdited.connect(lambda _: setattr(self, "_zip_user_set", True))
        row.addWidget(self.ed_zip, 1)
        row.addWidget(button("另存为…", on_click=self._pick_zip, min_width=96))
        card.add(row)
        row = QtWidgets.QHBoxLayout(); row.setSpacing(24)
        self.sw_raw = Switch("压缩包里同时附上原始数据", False)
        self.sw_sum = Switch("生成原位汇总图表（DRT 叠加图、二维图、汇总表）", False)
        self.sw_sum.setToolTip("把所有谱的 DRT 汇总到 summary/：DRT_all.xlsx、叠加图、DRT_map.png。\n"
                               "从“原位 EIS 分段”送过来的数据会自动打开，并带上电位和充放电分组。")
        row.addWidget(self.sw_raw)
        row.addWidget(self.sw_sum)
        row.addStretch(1)
        card.add(row)
        self.sw_origin = Switch("同时输出 Origin 脚本（在 Origin 里运行，直接得到数据表和画好的图）", False)
        self.sw_origin.setToolTip("压缩包里多一个 origin 文件夹：DRT_Origin.py 和使用说明。\n"
                                  "在装有 Origin 2021 及以上的电脑上运行这个脚本，就得到整理好的工作簿和 DRT / Nyquist 图。\n"
                                  "本机不需要安装 Origin。")
        card.add(self.sw_origin)
        self.body.addWidget(card)

        # 运行
        row = QtWidgets.QHBoxLayout(); row.setSpacing(12)
        self.pbar = QtWidgets.QProgressBar(); self.pbar.setValue(0)
        self.lb_prog = muted("", wrap=False)
        self.bt_open = button("打开所在文件夹", on_click=self._open_result_dir)
        self.bt_open.setEnabled(False)
        self.bt_run = button("正在加载计算模块…", "primary", on_click=self._run_or_stop, min_width=170)
        self.bt_run.setEnabled(False)
        row.addWidget(self.pbar, 1)
        row.addWidget(self.lb_prog)
        row.addWidget(self.bt_open)
        row.addWidget(self.bt_run)
        self.body.addLayout(row)

        self.log = LogView(min_height=120)
        self.body.addWidget(log_card(self.log), 1)
        self.log.append("正在加载计算模块（scipy / pyDRTtools），首次启动可能要十几秒…")

        self._inputs = [self.ed_in, self.cb_ext, self.sw_rec, self.group_row, self.cb_disc, self.cb_data,
                        self.cb_ind, self.cb_der, self.cb_lam, self.ed_lam, self.cb_shape, self.ed_fwhm, self.cb_tau,
                        self.ed_zip, self.sw_raw, self.sw_sum, self.sw_origin]
        self._load_settings()

    # ---------- 参数
    @staticmethod
    def _combo(items, current):
        cb = QtWidgets.QComboBox()
        cb.addItems(items)
        cb.setCurrentText(current)
        return cb

    def _apply_params(self, d):
        self.cb_disc.setCurrentText(d.discretization)
        self.cb_data.setCurrentText(d.data_used)
        self.cb_ind.setCurrentIndex(int(d.induct_idx))
        self.cb_der.setCurrentText(d.derivative)
        self.cb_lam.setCurrentText(d.param_select)
        self.ed_lam.setText(str(d.lambda_reg))
        self.cb_shape.setCurrentText(d.rbf_shape)
        self.ed_fwhm.setText(str(d.fwhm))
        self.cb_tau.setCurrentIndex(max(0, self.cb_tau.findData(d.tau_grid)))

    def _reset_params(self):
        self._apply_params(DRTParams())

    def params(self):
        """当前参数；λ 或 FWHM 不是有效数字时抛 ValueError。"""
        try:
            lam, fwhm = float(self.ed_lam.text()), float(self.ed_fwhm.text())
        except ValueError:
            raise ValueError("λ 数值或 FWHM 不是有效数字。")
        return DRTParams(
            discretization=self.cb_disc.currentText(), data_used=self.cb_data.currentText(),
            induct_idx=self.cb_ind.currentIndex(), derivative=self.cb_der.currentText(),
            param_select=self.cb_lam.currentText(), lambda_reg=lam,
            rbf_shape=self.cb_shape.currentText(), fwhm=fwhm, tau_grid=self.cb_tau.currentData())

    def params_with_summary(self):
        p = self.params()
        lam = f"λ = {p.lambda_reg:g}" if p.param_select == "custom" else f"λ 由 {p.param_select} 选取"
        text = (f"{p.discretization} · {p.data_used} · {INDUCTANCE[p.induct_idx]} · {p.derivative} · "
                f"{lam} · {p.rbf_shape} {p.fwhm:g}"
                + (" · 旧版 τ 网格" if p.tau_grid != TAU_GRIDS[0] else ""))
        return p, text

    def _load_settings(self):
        s = self.settings
        try:
            saved = json.loads(s.value("drt/params", "") or "{}")
            self._apply_params(DRTParams(**{**asdict(DRTParams()), **saved}))
        except Exception:
            pass
        self.cb_ext.setCurrentText(s.value("drt/ext", "txt 和 csv"))
        self.sw_raw.setChecked(s.value("drt/include_raw", False, type=bool))
        self.sw_origin.setChecked(s.value("drt/origin", False, type=bool))

    def _save_settings(self, params):
        s = self.settings
        s.setValue("drt/params", json.dumps(asdict(params)))
        s.setValue("drt/ext", self.cb_ext.currentText())
        s.setValue("drt/include_raw", self.sw_raw.isChecked())
        s.setValue("drt/origin", self.sw_origin.isChecked())
        s.setValue("drt/last_dir", self.ed_in.path())

    def _exts(self):
        return EXT_CHOICES[self.cb_ext.currentText()]

    # ---------- 计算模块加载
    def set_core(self, core):
        self.core = core
        self.bt_run.setText("开始处理")
        self.bt_run.setEnabled(True)
        self.log.append("计算模块已就绪。")

    def core_failed(self, tb):
        self.bt_run.setText("计算模块加载失败")
        self.log.append(tb)
        self.banner.show_message("<b>计算模块加载失败</b>，DRT 功能不可用，详情见日志。", "error")

    # ---------- 联动
    def receive_link(self, info):
        """从原位 EIS 分段页送来的结果：填入文件夹、打开子文件夹和汇总图表。"""
        pending = self._pending_link_state
        self._pending_link_state = None
        self._from_eis_link = True
        self._zip_user_set = False
        for ck in self.ck_groups.values():
            ck.setChecked(True)
        self.ed_in.setText(info["drt_dir"])
        self._on_input_changed()
        if isinstance(pending, dict):
            self._apply_link_pending(pending)
        g = info["by_group"]
        extra = f"；另有 {info['skipped']} 段缺少三列数据未送入" if info.get("skipped") else ""
        self.link_banner.show_message(
            f"<b>来自原位 EIS 分段</b>：{info['source']}，共 {info['count']} 条谱"
            f"（initial {g['initial']} / charge {g['charge']} / discharge {g['discharge']}）{extra}。"
            "确认参数后点“开始处理”。", "info", [("← 返回 EIS 分段", self.back_to_eis.emit)])
        self.banner.hide()

    def _apply_link_pending(self, pending: dict):
        """重新从分段页送入后，恢复之前工程里保存的分组勾选和汇总选项。"""
        groups = pending.get("groups")
        if isinstance(groups, dict):
            for g, ck in self.ck_groups.items():
                if g in groups and isinstance(groups[g], bool):
                    ck.blockSignals(True)
                    ck.setChecked(groups[g])
                    ck.blockSignals(False)
        for key, sw in (("recursive", self.sw_rec), ("insitu_summary", self.sw_sum)):
            if isinstance(pending.get(key), bool):
                sw.blockSignals(True)
                sw.setChecked(pending[key])
                sw.blockSignals(False)
        if pending.get("zip_user_set") and isinstance(pending.get("zip_path"), str) and pending["zip_path"]:
            self._zip_user_set = True
            self.ed_zip.setText(pending["zip_path"])
        self._on_input_changed()

    def _selected_groups(self):
        if self._manifest is None or not self.sw_rec.isChecked():
            return None
        sel = [g for g, ck in self.ck_groups.items() if ck.isChecked()]
        return None if len(sel) == len(GROUPS) else sel

    # ---------- 输入输出选择
    def _pick_input(self):
        d = QtWidgets.QFileDialog.getExistingDirectory(
            self, "选择数据文件夹", self.ed_in.path() or self.settings.value("drt/last_dir", ""))
        if d:
            self.ed_in.setText(os.path.normpath(d))

    def _pick_zip(self):
        start = self.ed_zip.text() or os.path.expanduser("~")
        p, _ = QtWidgets.QFileDialog.getSaveFileName(self, "保存结果压缩包", start, "ZIP 压缩包 (*.zip)")
        if p:
            if not p.lower().endswith(".zip"):
                p += ".zip"
            self.ed_zip.setText(os.path.normpath(p))
            self._zip_user_set = True

    def _files(self):
        return list_input_files(self.ed_in.path(), self._exts(), self.sw_rec.isChecked(), self._selected_groups())

    def _on_input_changed(self, *_):
        folder = self.ed_in.path()
        linked_before = self._manifest is not None
        self._manifest = None
        if folder and os.path.isfile(os.path.join(folder, MANIFEST_NAME)):
            self._manifest = True
        linked = self._manifest is not None
        if linked != linked_before or (linked and self.sender() is self.ed_in):
            # 是联动生成的文件夹：自动包含子文件夹、生成汇总图表
            for w, on in ((self.sw_rec, linked), (self.sw_sum, linked)):
                w.blockSignals(True); w.setChecked(on); w.blockSignals(False)
            if not linked:
                self.link_banner.hide()
                if self.sender() is self.ed_in:
                    self._from_eis_link = False
                    self._pending_link_state = None
        self.group_row.setVisible(linked and self.sw_rec.isChecked())
        if not folder:
            self.lb_count.setObjectName(""); self.lb_count.setText("尚未选择")
        elif not os.path.isdir(folder):
            self._count_label("文件夹不存在", False)
        else:
            n = len(self._files())
            hint = ""
            if n == 0 and not self.sw_rec.isChecked() and list_input_files(folder, self._exts(), True):
                hint = "（子文件夹里有，可打开“包含子文件夹”）"
            self._count_label(f"找到 {n} 个数据文件{hint}", n > 0)
            if not self._zip_user_set:
                self.ed_zip.setText(default_zip_path(folder))

    def _count_label(self, text, good):
        self.lb_count.setObjectName("Good" if good else "Bad")
        self.lb_count.style().unpolish(self.lb_count); self.lb_count.style().polish(self.lb_count)
        self.lb_count.setText(text)

    # 拖放文件夹到页面任意位置
    def dragEnterEvent(self, e):
        if e.mimeData().hasUrls() and not (self.worker and self.worker.isRunning()):
            e.acceptProposedAction()

    def dropEvent(self, e):
        for url in e.mimeData().urls():
            p = url.toLocalFile()
            if os.path.isfile(p):
                p = os.path.dirname(p)
            if os.path.isdir(p):
                self.ed_in.setText(os.path.normpath(p))
                break

    # ---------- 运行
    def _run_or_stop(self):
        if self.worker and self.worker.isRunning():
            self.worker.stop()
            self.bt_run.setEnabled(False)
            self.bt_run.setText("正在停止（当前文件算完后停止）…")
            return

        folder, zip_path = self.ed_in.path(), self.ed_zip.text().strip()
        if not os.path.isdir(folder):
            return Msg.warn(self, "请先选择一个存在的数据文件夹。")
        if not self._files():
            return Msg.warn(self, "这个文件夹里没有找到符合类型的数据文件。")
        if not zip_path:
            return Msg.warn(self, "请设置压缩包的保存位置。")
        if not zip_path.lower().endswith(".zip"):
            zip_path += ".zip"
            self.ed_zip.setText(zip_path)
        try:
            params = self.params()
        except ValueError as e:
            return Msg.warn(self, str(e))
        if os.path.exists(zip_path) and not Msg.ask(self, f"{zip_path}\n已存在，要覆盖吗？", "文件已存在"):
            return
        self._save_settings(params)

        self.log.clear()
        self.banner.hide()
        self.log.append(f"输入：{folder}")
        self.log.append("参数：" + ", ".join(f"{k}={v}" for k, v in asdict(params).items()))
        self.pbar.setRange(0, 1); self.pbar.setValue(0)
        self.lb_prog.setText("")
        self.bt_open.setEnabled(False)
        self._set_inputs_enabled(False)
        self.bt_run.setText("停止")
        set_kind(self.bt_run, "danger")
        self.status.emit("DRT：计算中…")

        core, exts, raw = self.core, self._exts(), self.sw_raw.isChecked()
        rec, groups, summ = self.sw_rec.isChecked(), self._selected_groups(), self.sw_sum.isChecked()
        origin = self.want_origin()

        def job(log, progress, should_stop):
            return core.process_folder(folder, zip_path, params, exts=exts, include_raw=raw, log=log,
                                       progress=progress, should_stop=should_stop,
                                       recursive=rec, subdirs=groups, insitu_summary=summ, origin=origin)

        self.worker = FuncWorker(job, self, quiet_errors=(FileNotFoundError, RuntimeError))
        self.worker.log.connect(self.log.append)
        self.worker.progress.connect(self._on_progress)
        self.worker.done.connect(self._on_done)
        self.worker.error.connect(self._on_error)
        self.worker.finished.connect(self._on_finished)
        self.worker.start()

    def _on_progress(self, done, total):
        self.pbar.setRange(0, max(total, 1))
        self.pbar.setValue(done)
        self.lb_prog.setText(f"{done} / {total}")
        self.status.emit(f"DRT：计算中 {done} / {total}")

    def _on_done(self, res):
        self.last_zip = res["zip_path"]
        self.bt_open.setEnabled(True)
        msg = f"成功 {len(res['ok'])} 个"
        if res["failed"]:
            msg += f"，失败 {len(res['failed'])} 个（见压缩包里的 parameters.txt）"
        if res["stopped"]:
            msg = "已中途停止。" + msg
        self.status.emit("DRT：" + msg)
        self.notify.emit("DRT 计算完成", msg, True)
        self.banner.show_message(f"<b>处理完成</b>：{msg}。结果已保存到 {res['zip_path']}", "success",
                                 [("打开所在文件夹", self._open_result_dir)])

    def _on_error(self, msg):
        self.status.emit("DRT：出错")
        self.notify.emit("DRT 没有完成", msg, False)
        self.banner.show_message(f"<b>没有完成</b>：{msg}", "error")

    def _on_finished(self):
        self._set_inputs_enabled(True)
        self.bt_run.setEnabled(True)
        self.bt_run.setText("开始处理")
        set_kind(self.bt_run, "primary")

    def _set_inputs_enabled(self, on):
        for w in self._inputs:
            w.setEnabled(on)
        if on:
            self.ed_lam.setEnabled(self.cb_lam.currentText() == "custom")

    def want_origin(self):
        """是否同时输出 Origin 脚本。"""
        return self.sw_origin.isChecked()

    def _open_result_dir(self):
        if self.last_zip:
            reveal_in_explorer(self.last_zip)

    def is_running(self):
        return bool(self.worker and self.worker.isRunning())

    def stop_and_wait(self):
        if self.is_running():
            self.worker.stop()
            self.worker.wait(30000)

    # ---------- 工程保存 / 恢复
    def project_state(self, ref):
        folder = self.ed_in.path()
        if not folder and self._pending_link_state is None:
            return None
        def _safe_float_or_str(text):
            s = text.strip()
            try:
                v = float(s)
                return v if v == v and abs(v) != float("inf") else s
            except ValueError:
                return s
        return {
            "input_dir": ref(folder, kind="dir") if folder else None,
            "from_eis_link": bool(self._from_eis_link or self._manifest is not None),
            "ext": self.cb_ext.currentText(),
            "recursive": bool(self.sw_rec.isChecked()),
            "groups": {g: bool(ck.isChecked()) for g, ck in self.ck_groups.items()},
            "params": {
                "discretization": self.cb_disc.currentText(),
                "data_used": self.cb_data.currentText(),
                "induct_idx": int(self.cb_ind.currentIndex()),
                "derivative": self.cb_der.currentText(),
                "param_select": self.cb_lam.currentText(),
                "lambda_reg": _safe_float_or_str(self.ed_lam.text()),
                "rbf_shape": self.cb_shape.currentText(),
                "fwhm": _safe_float_or_str(self.ed_fwhm.text()),
                "tau_grid": self.cb_tau.currentData(),
            },
            "zip_path": self.ed_zip.text().strip(),
            "zip_user_set": bool(self._zip_user_set),
            "include_raw": bool(self.sw_raw.isChecked()),
            "insitu_summary": bool(self.sw_sum.isChecked()),
            "origin": bool(self.sw_origin.isChecked()),
        }

    def reset_project_state(self):
        self._from_eis_link = False
        self._pending_link_state = None
        self._zip_user_set = False
        self._manifest = None
        self.last_zip = None
        self.bt_open.setEnabled(False)
        self.banner.hide()
        self.link_banner.hide()
        self.pbar.setRange(0, 1)
        self.pbar.setValue(0)
        self.lb_prog.setText("")
        self.ed_in.blockSignals(True)
        self.ed_in.clear()
        self.ed_in.blockSignals(False)
        self.ed_zip.clear()
        for ck in self.ck_groups.values():
            ck.blockSignals(True)
            ck.setChecked(True)
            ck.blockSignals(False)
        for sw in (self.sw_rec, self.sw_sum):
            sw.blockSignals(True)
            sw.setChecked(False)
            sw.blockSignals(False)
        self._load_settings()
        self._on_input_changed()

    def load_project_state(self, state, paths) -> list[str]:
        notes: list[str] = []
        self.reset_project_state()
        if not isinstance(state, dict):
            return notes

        d = DRTParams()
        p = state.get("params") if isinstance(state.get("params"), dict) else {}
        disc = p.get("discretization", d.discretization)
        if disc not in DISCRETIZATIONS:
            notes.append("DRT：离散方法无效，已用默认")
            disc = d.discretization
        data_used = p.get("data_used", d.data_used)
        if data_used not in DATA_USED:
            notes.append("DRT：使用数据选项无效，已用默认")
            data_used = d.data_used
        ind_idx = p.get("induct_idx", d.induct_idx)
        if isinstance(ind_idx, bool) or not isinstance(ind_idx, int) or not (0 <= ind_idx < len(INDUCTANCE)):
            notes.append("DRT：电感处理选项无效，已用默认")
            ind_idx = d.induct_idx
        deriv = p.get("derivative", d.derivative)
        if deriv not in DERIVATIVES:
            notes.append("DRT：正则化导数无效，已用默认")
            deriv = d.derivative
        lam_m = p.get("param_select", d.param_select)
        if lam_m not in LAMBDA_METHODS:
            notes.append("DRT：λ 选择方法无效，已用默认")
            lam_m = d.param_select
        lam_raw = p.get("lambda_reg", d.lambda_reg)
        try:
            lam_val = float(lam_raw)
            if not (lam_val == lam_val and abs(lam_val) != float("inf") and lam_val >= 0):
                raise ValueError
        except (TypeError, ValueError):
            notes.append("DRT：λ 数值无效，已用默认")
            lam_val = d.lambda_reg
        rbf_shape = p.get("rbf_shape", d.rbf_shape)
        if rbf_shape not in RBF_SHAPES:
            notes.append("DRT：RBF 形状控制无效，已用默认")
            rbf_shape = d.rbf_shape
        fwhm_raw = p.get("fwhm", d.fwhm)
        try:
            fwhm_val = float(fwhm_raw)
            if not (fwhm_val == fwhm_val and abs(fwhm_val) != float("inf") and fwhm_val > 0):
                raise ValueError
        except (TypeError, ValueError):
            notes.append("DRT：FWHM 数值无效，已用默认")
            fwhm_val = d.fwhm
        tau_grid = p.get("tau_grid", d.tau_grid)
        if tau_grid not in TAU_GRIDS:
            notes.append("DRT：τ 网格无效，已用默认")
            tau_grid = d.tau_grid

        self._apply_params(DRTParams(
            discretization=disc, data_used=data_used, induct_idx=ind_idx, derivative=deriv,
            param_select=lam_m, lambda_reg=lam_val, rbf_shape=rbf_shape, fwhm=fwhm_val, tau_grid=tau_grid,
        ))
        self.ed_lam.setEnabled(self.cb_lam.currentText() == "custom")

        ext = state.get("ext", "txt 和 csv")
        if ext in EXT_CHOICES:
            self.cb_ext.setCurrentText(ext)
        else:
            notes.append("DRT：文件类型无效，已用默认")

        for key, label, sw in (("include_raw", "附上原始数据", self.sw_raw),
                               ("origin", "输出 Origin 脚本", self.sw_origin)):
            val = state.get(key)
            if isinstance(val, bool):
                sw.setChecked(val)
            elif val is not None:
                notes.append(f"DRT：{label}设置无效，已用默认")

        groups_state = state.get("groups") if isinstance(state.get("groups"), dict) else {}
        for g, ck in self.ck_groups.items():
            if g in groups_state:
                if isinstance(groups_state[g], bool):
                    ck.blockSignals(True)
                    ck.setChecked(groups_state[g])
                    ck.blockSignals(False)
                else:
                    notes.append(f"DRT：分组 {g} 勾选无效，已用默认")

        rec_val = state.get("recursive")
        sum_val = state.get("insitu_summary")
        zip_path = state.get("zip_path") if isinstance(state.get("zip_path"), str) else ""
        zip_user = bool(state.get("zip_user_set", False))
        from_link = bool(state.get("from_eis_link", False))

        fid = state.get("input_dir")
        if fid is not None and isinstance(fid, str) and fid in paths:
            self._zip_user_set = zip_user
            self._from_eis_link = from_link
            self.ed_in.setText(paths[fid])
            if isinstance(rec_val, bool):
                self.sw_rec.blockSignals(True)
                self.sw_rec.setChecked(rec_val)
                self.sw_rec.blockSignals(False)
            if isinstance(sum_val, bool):
                self.sw_sum.blockSignals(True)
                self.sw_sum.setChecked(sum_val)
                self.sw_sum.blockSignals(False)
            if zip_path and (zip_user or not self.ed_zip.text().strip()):
                self.ed_zip.setText(zip_path)
            self._on_input_changed()
        else:
            if isinstance(rec_val, bool):
                self.sw_rec.blockSignals(True)
                self.sw_rec.setChecked(rec_val)
                self.sw_rec.blockSignals(False)
            if isinstance(sum_val, bool):
                self.sw_sum.blockSignals(True)
                self.sw_sum.setChecked(sum_val)
                self.sw_sum.blockSignals(False)
            if zip_path:
                self._zip_user_set = zip_user
                self.ed_zip.setText(zip_path)
            if fid is not None or from_link:
                if from_link:
                    self._from_eis_link = True
                    self._pending_link_state = {
                        "groups": {g: ck.isChecked() for g, ck in self.ck_groups.items()},
                        "recursive": self.sw_rec.isChecked(),
                        "insitu_summary": self.sw_sum.isChecked(),
                        "zip_path": zip_path,
                        "zip_user_set": zip_user,
                    }
                    notes.append("DRT 分析：这些谱来自原位 EIS 分段的临时文件，请在分段页重新送入")
                else:
                    notes.append(f"DRT 分析：找不到输入文件夹（{fid}），已跳过")
        return notes
