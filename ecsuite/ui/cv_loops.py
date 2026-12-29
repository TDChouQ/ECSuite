# -*- coding: utf-8 -*-
"""CV 页的“选圈与热图”卡片：读取每一圈，按扫速选圈，预览并导出不同扫速 CV 的热图。计算都在 core/cv_map.py。"""
import dataclasses
import os
import re
from pathlib import Path

from PyQt5 import QtCore, QtGui, QtWidgets
from PyQt5.QtCore import Qt

from ..core import cv_map
from . import theme
from .pages.cycler_page import PlotCanvas
from .widgets import Card, button, muted
from .workers import FuncWorker

COLS = ["选用", "Segment", "来源文件", "扫速 (mV/s)", "第几圈", "电位范围 (V)", "最大电流 (mA)", "最小电流 (mA)", "备注"]
C_CHECK, C_SEG, C_FILE, C_RATE, C_NO, C_RANGE, C_MAX, C_MIN, C_NOTE = range(9)
PICKS = [("最后一圈", "last"), ("第 1 圈", 1), ("第 2 圈", 2), ("第 3 圈", 3), ("第 4 圈", 4), ("第 5 圈", 5)]


def split_numbers(text: str) -> list[float]:
    """“0.1 0.2，0.5”→ [0.1, 0.2, 0.5]；有不是数字的内容时抛出 SelectError。"""
    parts = [p for p in re.split(r"[\s,，;；、]+", text.strip()) if p]
    try:
        return [float(p) for p in parts]
    except ValueError:
        raise cv_map.SelectError(f"有不是数字的内容：{text.strip()}")


class LoopCard(Card):
    log = QtCore.pyqtSignal(str)
    exported = QtCore.pyqtSignal(object)        # export_cv_map 的返回值
    failed = QtCore.pyqtSignal(str)
    changed = QtCore.pyqtSignal()               # 读取、选圈或扫速变了

    def __init__(self, settings, get_files, get_out_dir):
        """get_files() 返回检查过的输入文件列表（检查不通过时自己提示并返回 None）；get_out_dir() 返回输出文件夹。"""
        super().__init__("选圈与热图（不同扫速 CV）", "一个扫速测了几圈时，在这里选用哪一圈")
        self.settings, self.get_files, self.get_out_dir = settings, get_files, get_out_dir
        self.loops, self.files, self.worker, self._syncing = [], [], None, False

        self.ed_rates = QtWidgets.QLineEdit()
        self.ed_rates.setPlaceholderText("按测量顺序填，如 0.1 0.2 0.5 1")
        self.ed_counts = QtWidgets.QLineEdit()
        self.ed_counts.setPlaceholderText("如 3，或 3 2 2 2")
        self.cb_pick = QtWidgets.QComboBox()
        for text, val in PICKS:
            self.cb_pick.addItem(text, val)
        self.bt_load = button("读取各圈", on_click=self.load, min_width=96)
        self.bt_apply = button("应用", on_click=self.apply, min_width=72)
        g = QtWidgets.QGridLayout()
        g.setHorizontalSpacing(10)
        g.setVerticalSpacing(4)
        for col, (label, wid) in enumerate((("扫速（mV/s）", self.ed_rates), ("每个扫速几圈", self.ed_counts),
                                            ("选第几圈", self.cb_pick))):
            g.addWidget(muted(label, wrap=False), 0, col + 1)
            g.addWidget(wid, 1, col + 1)
        g.addWidget(self.bt_load, 1, 0)
        g.addWidget(self.bt_apply, 1, 4)
        g.setColumnStretch(1, 5)
        g.setColumnStretch(2, 2)
        g.setColumnStretch(3, 1)
        self.add(g)

        self.lb_note = muted("")
        self.add(self.lb_note)

        self.table = QtWidgets.QTableWidget(0, len(COLS))
        self.table.setHorizontalHeaderLabels(COLS)
        self.table.verticalHeader().hide()
        self.table.setAlternatingRowColors(True)
        self.table.setSelectionMode(QtWidgets.QAbstractItemView.NoSelection)
        self.table.setMinimumHeight(260)
        head = self.table.horizontalHeader()
        head.setSectionResizeMode(QtWidgets.QHeaderView.ResizeToContents)
        head.setSectionResizeMode(C_FILE, QtWidgets.QHeaderView.Stretch)
        self.table.itemChanged.connect(self._item_changed)
        self.add(self.table)

        self.plot = PlotCanvas(min_h=300)
        self.plot.setFixedHeight(330)
        self.plot.canvas.wheelEvent = lambda ev: ev.ignore()      # 鼠标停在图上时滚轮仍然滚动页面
        self.add(self.plot)

        row = QtWidgets.QHBoxLayout()
        row.addWidget(muted("ZIP 里有热图 PNG、Excel 数据和 Origin 脚本。每个扫速勾一圈；多勾的圈只画进曲线图。"), 1)
        self.bt_export = button("导出热图", "primary", on_click=self.export, min_width=110)
        row.addWidget(self.bt_export)
        self.add(row)

        self.ed_rates.setText(settings.value("cv/map_rates", ""))
        self.ed_counts.setText(settings.value("cv/map_counts", "3"))
        i = self.cb_pick.findText(settings.value("cv/map_pick", PICKS[0][0]))
        self.cb_pick.setCurrentIndex(max(i, 0))
        self.ed_rates.returnPressed.connect(self.apply)
        self.ed_counts.returnPressed.connect(self.apply)
        self.clear()

    # ---------- 状态
    def is_running(self) -> bool:
        return self.worker is not None and self.worker.isRunning()

    def clear(self):
        """输入文件变了：丢掉已读取的圈，避免用旧数据导出。"""
        self.loops, self.files = [], []
        self._note("先选好上面的文件，再点“读取各圈”。东华文件里没有扫速，需要填；辰华的扫速从文件里读。")
        self._fill()

    def _note(self, text):
        self.lb_note.setText(text)

    def _busy(self, on: bool):
        for x in (self.bt_load, self.table):
            x.setEnabled(not on)
        self._sync_enabled(on)

    def _from_file(self) -> bool:
        """扫速是否已经从文件里读到（辰华）。"""
        return bool(self.loops) and self._rates_read

    def _sync_enabled(self, busy=False):
        manual = not self._from_file()
        self.ed_rates.setEnabled(manual and not busy)
        self.ed_counts.setEnabled(manual and not busy)
        self.bt_apply.setEnabled(bool(self.loops) and not busy)
        self.bt_export.setEnabled(self.plot.isVisibleTo(self) and not busy)

    def _start(self, job, on_done):
        self._busy(True)
        self.worker = FuncWorker(job, self, quiet_errors=(ValueError,))
        self.worker.log.connect(self.log)
        self.worker.done.connect(on_done)
        self.worker.error.connect(self._error)
        self.worker.finished.connect(lambda: self._busy(False))
        self.worker.start()

    def _error(self, msg):
        self._note(f"出错：{msg}")
        self.failed.emit(msg)

    # ---------- 读取和选圈
    def load(self):
        if self.is_running():
            return
        files = self.get_files()
        if not files:
            return
        self.clear()
        self._note("正在读取…")

        def done(loops):
            self.loops, self.files = loops, list(files)
            self._rates_read = all(lp.rate is not None for lp in loops)
            n = sum(lp.complete for lp in loops)
            if self._rates_read or self.ed_rates.text().strip():
                self.apply()
            else:
                self._note(f"读到 {len(loops)} 段，其中 {n} 圈完整。填好扫速和每个扫速的圈数后点“应用”。")
                self._fill()
        self._start(lambda log, progress, should_stop: cv_map.load_loops(files, log=log), done)

    def apply(self, save_settings: bool = True):
        if not self.loops:
            return
        try:
            notes = []
            if not self._from_file():
                counts = split_numbers(self.ed_counts.text())
                if not counts or any(c != int(c) for c in counts):
                    raise cv_map.SelectError("每个扫速的圈数要填整数，如 3，或 3 2 2 2。")
                notes += cv_map.assign_rates(self.loops, split_numbers(self.ed_rates.text()), [int(c) for c in counts])
            notes += cv_map.pick(self.loops, self.cb_pick.currentData())
            self._note("  ".join(notes) or "已选好。可以在表里改勾选，或直接改某一圈的扫速。")
            if save_settings:
                self.settings.setValue("cv/map_rates", self.ed_rates.text().strip())
                self.settings.setValue("cv/map_counts", self.ed_counts.text().strip())
                self.settings.setValue("cv/map_pick", self.cb_pick.currentText())
        except cv_map.SelectError as e:
            self._note(str(e))
        self._fill()

    def _fill(self, notify=True):
        self._syncing = True
        t = self.table
        t.setRowCount(len(self.loops))
        gray = QtGui.QColor(theme.current()["muted"])
        for r, lp in enumerate(self.loops):
            no = cv_map.loop_number(self.loops, lp)
            texts = ["", str(lp.seg), lp.file, "" if lp.rate is None else f"{lp.rate:g}", "" if no is None else str(no),
                     f"{lp.e.min():.3f} ~ {lp.e.max():.3f}", f"{lp.i_max * 1000:.4g}", f"{lp.i_min * 1000:.4g}",
                     "" if lp.complete else "不完整"]
            for c, text in enumerate(texts):
                it = QtWidgets.QTableWidgetItem(text)
                flags = Qt.ItemIsEnabled
                if c == C_CHECK:
                    if lp.complete:
                        flags |= Qt.ItemIsUserCheckable
                        it.setCheckState(Qt.Checked if lp.selected else Qt.Unchecked)
                elif c == C_RATE and lp.complete:
                    flags |= Qt.ItemIsEditable
                elif c == C_FILE:
                    it.setToolTip(lp.file)
                if not lp.complete:
                    it.setForeground(gray)
                it.setFlags(flags)
                t.setItem(r, c, it)
        t.setVisible(bool(self.loops))
        self._syncing = False
        if notify:
            self.changed.emit()
        self._preview()

    def _item_changed(self, item):
        if self._syncing:
            return
        lp = self.loops[item.row()]
        if item.column() == C_CHECK:
            lp.selected = item.checkState() == Qt.Checked
        elif item.column() == C_RATE:
            try:
                vals = split_numbers(item.text())
                if len(vals) > 1 or any(not 0 < v < float("inf") for v in vals):
                    raise cv_map.SelectError("扫速要填一个大于 0 的数，单位 mV/s。")
                lp.rate = vals[0] if vals else None
            except cv_map.SelectError as e:
                self._note(str(e))
        # 编辑结束后再重填表格，避免在 itemChanged 里替换正在用的单元格
        QtCore.QTimer.singleShot(0, self._fill)

    # ---------- 预览和导出
    def out_name(self) -> str:
        """导出文件名的前缀。"""
        return Path(self.files[0]).stem if len(self.files) == 1 else (Path(self.files[0]).parent.name or "CHI_CV")

    def _preview(self):
        if not self.loops:
            self.plot.hide()
            return self._sync_enabled(self.is_running())
        try:
            m = cv_map.build_map(self.loops)
        except cv_map.SelectError as e:
            self.plot.hide()
            if any(lp.selected for lp in self.loops):
                self._note(str(e))
        else:
            if m["notes"]:
                self._note("  ".join(m["notes"]))

            def draw(fig, style):
                fig.set_layout_engine("constrained")
                cv_map.draw_map(fig, m, theme.plot_colors())
            self.plot.show()
            self.plot.render(draw)
        self._sync_enabled(self.is_running())

    def theme_changed(self):
        self._fill(notify=False)

    def diffusion_info(self, files):
        """选中的圈换成扩散系数页要的列表；没选好、或读的不是这些文件时返回 None。"""
        if not self.loops or list(files or []) != self.files:
            return None
        try:
            return {**cv_map.diffusion_lists(self.loops), "picked": True}
        except cv_map.SelectError:
            return None

    def export(self):
        if self.is_running() or not self.loops:
            return
        out_dir = self.get_out_dir()
        if not out_dir:
            return
        name = self.out_name()
        loops = [dataclasses.replace(lp) for lp in self.loops]
        self._start(lambda log, progress, should_stop: cv_map.export_cv_map(loops, out_dir, name, log=log),
                    self.exported.emit)

    # ---------- 工程保存 / 恢复
    def project_state(self) -> dict:
        loops_data = None
        if self.loops:
            loops_data = [
                {"seg": int(lp.seg), "file": lp.file, "selected": bool(lp.selected), "rate": lp.rate}
                for lp in self.loops
            ]
        return {
            "rates": self.ed_rates.text().strip(),
            "counts": self.ed_counts.text().strip(),
            "pick": self.cb_pick.currentData(),
            "loaded": bool(self.loops),
            "loops": loops_data,
        }

    def reset_project_state(self):
        self.ed_rates.setText(self.settings.value("cv/map_rates", ""))
        self.ed_counts.setText(self.settings.value("cv/map_counts", "3"))
        i = self.cb_pick.findText(self.settings.value("cv/map_pick", PICKS[0][0]))
        self.cb_pick.setCurrentIndex(max(i, 0))
        self.clear()

    def load_project_state(self, state, files: list[str]) -> list[str]:
        notes: list[str] = []
        if not isinstance(state, dict):
            return notes
        rates = state.get("rates", "")
        if isinstance(rates, str):
            self.ed_rates.setText(rates)
        else:
            notes.append("CV 选圈：扫速设置无效，已用默认")
        counts = state.get("counts", "")
        if isinstance(counts, str):
            self.ed_counts.setText(counts)
        else:
            notes.append("CV 选圈：圈数设置无效，已用默认")
        pick = state.get("pick", "last")
        idx = self.cb_pick.findData(pick)
        if idx >= 0:
            self.cb_pick.setCurrentIndex(idx)
        else:
            self.cb_pick.setCurrentIndex(0)
            notes.append("CV 选圈：选圈方式无效，已用默认")

        if state.get("loaded") and files:
            saved_loops = state.get("loops") if isinstance(state.get("loops"), list) else None
            self.clear()
            self._note("正在读取…")

            def done(loops):
                self.loops, self.files = loops, list(files)
                self._rates_read = all(lp.rate is not None for lp in loops)
                if saved_loops is not None:
                    by_key = {}
                    for item in saved_loops:
                        if isinstance(item, dict) and "seg" in item and "file" in item:
                            by_key[(int(item["seg"]), str(item["file"]))] = item
                    for lp in self.loops:
                        rec = by_key.get((int(lp.seg), lp.file))
                        if rec is not None:
                            lp.selected = bool(rec.get("selected", False))
                            rval = rec.get("rate")
                            if isinstance(rval, (int, float)) and not isinstance(rval, bool) and rval > 0:
                                lp.rate = float(rval)
                            elif rval is None:
                                lp.rate = None
                    self._note("已恢复选圈设置。")
                    self._fill()
                elif self._rates_read or self.ed_rates.text().strip():
                    self.apply(save_settings=False)
                else:
                    n = sum(lp.complete for lp in loops)
                    self._note(f"读到 {len(loops)} 段，其中 {n} 圈完整。填好扫速和每个扫速的圈数后点“应用”。")
                    self._fill()

            self._start(lambda log, progress, should_stop: cv_map.load_loops(files, log=log), done)
        return notes
