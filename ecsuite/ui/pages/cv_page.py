# -*- coding: utf-8 -*-
"""CV 分段导出页（支持东华 xlsx/xls/txt/csv 与辰华 CHI txt）。"""
import os
from pathlib import Path

from PyQt5 import QtCore, QtWidgets

from ..instrument import instrument_label, normalize_instrument
from ..widgets import (Page, Card, PathEdit, Switch, Banner, LogView, log_card,
                       button, muted, Msg, reveal_in_explorer)
from ..workers import FuncWorker

DONGHUA_EXTS = (".xlsx", ".xls", ".txt", ".csv")
CHI_EXTS = (".txt",)


class CVPage(Page):
    send_to_diffusion = QtCore.pyqtSignal(str, object)        # (segment_extrema.xlsx 路径, scan_rate 或 None)
    request_switch_instrument = QtCore.pyqtSignal(str)

    def __init__(self, settings, instrument="donghua"):
        super().__init__("CV 分段导出",
                         "读取东华工作站导出的循环伏安（Multiple CV）数据（.xlsx/.xls/.txt/.csv），"
                         "按 Segment 拆分成 txt，并汇总每段的峰电流。")
        self.settings = settings
        self.instrument = normalize_instrument(instrument)
        self.worker = None
        self.last_zip = None
        self.last_scan_rate = None

        self.banner = Banner()
        self.body.addWidget(self.banner)

        # 文件
        card = Card("文件", "可以把文件 / 文件夹直接拖到输入框里")
        self.lb_in = QtWidgets.QLabel("CV 数据文件")
        self.ed_xlsx = PathEdit("file", DONGHUA_EXTS, "东华工作站导出的 CV 数据（.xlsx / .xls / .txt / .csv）")
        self.ed_out = PathEdit("dir", placeholder="结果 ZIP 保存到这个文件夹")
        self.ed_xlsx.textChanged.connect(self._auto_out)
        g = QtWidgets.QGridLayout()
        g.setHorizontalSpacing(10)
        g.setVerticalSpacing(8)
        g.addWidget(self.lb_in, 0, 0)
        g.addWidget(self.ed_xlsx, 0, 1)
        g.addWidget(button("浏览…", on_click=self._pick_file, min_width=84), 0, 2)
        g.addWidget(QtWidgets.QLabel("输出文件夹"), 1, 0)
        g.addWidget(self.ed_out, 1, 1)
        g.addWidget(button("选择…", on_click=self._pick_out, min_width=84), 1, 2)
        g.setColumnStretch(1, 1)
        card.add(g)
        self.body.addWidget(card)

        # 选项
        card = Card("选项")
        self.sw_figs = Switch("生成每个 Segment 的 CV 图（figures）", True)
        card.add(self.sw_figs)
        card.add(muted("导出的 ZIP 与源文件同名，包含 datas/、figures/（可选）和 segment_extrema.xlsx"))
        self.body.addWidget(card)

        # 运行
        row = QtWidgets.QHBoxLayout()
        row.setSpacing(12)
        self.pbar = QtWidgets.QProgressBar()
        self.pbar.setRange(0, 1); self.pbar.setValue(0)
        self.bt_run = button("开始处理", "primary", on_click=self.run, min_width=120)
        row.addWidget(self.pbar, 1)
        row.addWidget(self.bt_run)
        self.body.addLayout(row)

        # 日志
        self.log = LogView()
        self.body.addWidget(log_card(self.log), 1)

        self.ed_out.setText(settings.value("cv/out_dir", ""))
        self.sw_figs.setChecked(settings.value("cv/figs", True, type=bool))
        self._out_auto = not self.ed_out.text()
        self.set_instrument(self.instrument)

    # ---------- 仪器切换
    def set_instrument(self, name):
        self.instrument = normalize_instrument(name)
        if self.instrument == "chi":
            self.lb_desc.setText(
                "读取辰华（CHI）导出的循环伏安（.txt），自动按拐点分圈导出 txt，并汇总每圈峰电流与扫速。"
            )
            self.lb_in.setText("CHI CV 文件")
            self.ed_xlsx.exts = CHI_EXTS
            self.ed_xlsx.setPlaceholderText("辰华工作站导出的 CV 数据（.txt，单个文件为一次 CV 测试）")
        else:
            self.lb_desc.setText(
                "读取东华工作站导出的循环伏安（Multiple CV）数据（.xlsx / .xls / .txt / .csv），"
                "按 Segment 拆分成 txt，并汇总每段的峰电流。"
            )
            self.lb_in.setText("CV 数据文件")
            self.ed_xlsx.exts = DONGHUA_EXTS
            self.ed_xlsx.setPlaceholderText("东华工作站导出的 CV 数据（.xlsx / .xls / .txt / .csv）")

    # ---------- 选择
    def _auto_out(self, text):
        p = self.ed_xlsx.path()
        if getattr(self, "_out_auto", False) and os.path.isfile(p):
            self.ed_out.setText(os.path.dirname(p))

    def _pick_file(self):
        start = os.path.dirname(self.ed_xlsx.path()) or self.settings.value("cv/last_dir", "")
        if self.instrument == "chi":
            filt = "辰华 CV 文件 (*.txt);;所有文件 (*.*)"
            title = "选择辰华 CV 文件"
        else:
            filt = "东华 CV 文件 (*.xlsx *.xls *.txt *.csv);;所有文件 (*.*)"
            title = "选择 CV 数据文件"
        p, _ = QtWidgets.QFileDialog.getOpenFileName(self, title, start, filt)
        if p:
            self.ed_xlsx.setText(os.path.normpath(p))

    def _pick_out(self):
        d = QtWidgets.QFileDialog.getExistingDirectory(self, "选择输出文件夹", self.ed_out.path())
        if d:
            self._out_auto = False
            self.ed_out.setText(os.path.normpath(d))

    # ---------- 运行
    def run(self):
        if self.worker and self.worker.isRunning():
            return
        src, out_dir = self.ed_xlsx.path(), self.ed_out.path()
        if not src:
            return Msg.warn(self, "请先选择 CV 数据文件")
        if not os.path.isfile(src):
            return Msg.warn(self, f"文件不存在：{src}")
        if not out_dir:
            return Msg.warn(self, "请先选择输出文件夹")

        from ...core import readers
        try:
            fmt = readers.detect_format(src)
        except Exception as e:
            return Msg.error(self, f"读取文件失败：{e}")

        if fmt == "unknown":
            return Msg.error(
                self,
                f"无法识别文件格式：{Path(src).name}\n请确认该文件是东华或辰华工作站导出的 CV 数据。",
            )
        if fmt != self.instrument:
            target_label = instrument_label(fmt)
            if not Msg.ask_switch(self, f"这像是{target_label}数据，要切换到{target_label}吗？"):
                return
            self.request_switch_instrument.emit(fmt)

        figs = self.sw_figs.isChecked()
        self.settings.setValue("cv/out_dir", out_dir)
        self.settings.setValue("cv/last_dir", os.path.dirname(src))
        self.settings.setValue("cv/figs", figs)

        self.banner.hide()
        self.pbar.setRange(0, 0)
        self.bt_run.setEnabled(False)
        self.bt_run.setText("处理中…")
        self.log.append("开始处理...")
        self.status.emit("CV 分段：处理中…")

        def job(log, progress, should_stop):
            from ...core import cv
            return cv.export_cv_zip(src, out_dir, figs, log, progress)

        self.worker = FuncWorker(job, self, quiet_errors=(ValueError,))
        self.worker.log.connect(self.log.append)
        self.worker.progress.connect(lambda d, t: (self.pbar.setRange(0, max(t, 1)), self.pbar.setValue(d)))
        self.worker.done.connect(self._done)
        self.worker.error.connect(self._error)
        self.worker.finished.connect(self._finished)
        self.worker.start()

    def _done(self, res):
        self.last_zip = res["zip_path"]
        self.last_scan_rate = res.get("scan_rate")
        self.pbar.setRange(0, 1); self.pbar.setValue(1)
        self.status.emit(f"CV 分段：完成，共 {res['segments']} 个 Segment")
        self.notify.emit("CV 分段完成", f"共 {res['segments']} 个 Segment，已保存 {os.path.basename(res['zip_path'])}", True)
        extra = f"（扫速 {self.last_scan_rate:g} V/s）" if self.last_scan_rate is not None else ""
        self.banner.show_message(
            f"<b>处理完成</b>：共 {res['segments']} 个 Segment{extra}，已保存到 {res['zip_path']}", "success",
            [("用此结果计算扩散系数 →", self._to_diffusion),
             ("打开所在文件夹", lambda: reveal_in_explorer(self.last_zip))])

    def _error(self, msg):
        self.pbar.setRange(0, 1); self.pbar.setValue(0)
        self.log.append(f"[错误] {msg}")
        self.status.emit("CV 分段：出错")
        self.notify.emit("CV 分段出错", msg, False)
        self.banner.show_message(f"<b>处理失败</b>：{msg}", "error")

    def _finished(self):
        self.bt_run.setEnabled(True)
        self.bt_run.setText("开始处理")

    def _to_diffusion(self):
        try:
            from ...core import cv
            p = cv.extract_extrema(self.last_zip)
        except Exception as e:
            return Msg.error(self, f"取出 segment_extrema.xlsx 失败：{e}")
        self.log.append(f"已取出：{p}")
        self.send_to_diffusion.emit(p, self.last_scan_rate)
