# -*- coding: utf-8 -*-
"""活化能页：不同温度下的电阻 → Arrhenius 直线拟合。"""
import math
import os

from PyQt5 import QtCore, QtGui, QtWidgets
from PyQt5.QtCore import Qt

from .. import theme
from ..widgets import Banner, Card, Msg, Page, button, muted, reveal_in_explorer

ROWS = 8
FORM_ITEMS = (("ln(1/R) 对 1/T", "1/R"), ("ln(T/R) 对 1/T", "T/R"))
INTRO = "每行一个温度，至少 3 个，建议 4～5 个。测量时要等电池温度稳定，各温度的荷电状态要相同。"
FORM_NOTE = "T/R 的结果比 1/R 大约 2.5 kJ/mol（室温附近）。和文献比较、发表时要说明用的是哪一种。"


class ArrheniusPage(Page):
    back_to_fit = QtCore.pyqtSignal()

    def __init__(self, settings):
        super().__init__("活化能", "由不同温度下的界面电阻或电荷转移电阻，按 Arrhenius 公式求表观活化能。")
        self.settings = settings
        self.results = []
        self.canvas = self.fig = None
        self._source_note = ""

        self.banner = Banner()
        self.body.addWidget(self.banner)
        cols = QtWidgets.QHBoxLayout()
        cols.setSpacing(12)
        left, right = QtWidgets.QVBoxLayout(), QtWidgets.QVBoxLayout()
        left.setSpacing(12)
        right.setSpacing(12)
        cols.addLayout(left, 5)
        cols.addLayout(right, 6)
        self.body.addLayout(cols, 1)

        card = Card("数据", "可从 Excel 复制后按 Ctrl+V 粘贴")
        card.add(muted(INTRO))
        self.table = QtWidgets.QTableWidget(ROWS, 3)
        self.table.setMinimumHeight(180)
        self.table.verticalHeader().setDefaultSectionSize(26)
        self.table.verticalHeader().setStyleSheet("QHeaderView { background: transparent; }")
        self.table.horizontalHeader().setSectionResizeMode(QtWidgets.QHeaderView.Stretch)
        self.table.horizontalHeader().sectionDoubleClicked.connect(self._rename)
        self.table.horizontalHeader().setToolTip("双击电阻的列名可以改名")
        self._set_headers(["Rsei", "Rct"])
        self.table.installEventFilter(self)
        card.add(self.table, 1)
        row = QtWidgets.QHBoxLayout()
        row.setSpacing(8)
        row.addWidget(button("加一行", on_click=lambda: self.table.setRowCount(self.table.rowCount() + 1)))
        row.addWidget(button("加一列电阻", on_click=self._add_column))
        row.addWidget(button("清空", on_click=self.clear))
        row.addStretch(1)
        card.add(row)
        left.addWidget(card, 1)

        card = Card("计算")
        self.cb_form = QtWidgets.QComboBox()
        for text, key in FORM_ITEMS:
            self.cb_form.addItem(text, key)
        k = self.cb_form.findData(settings.value("arrhenius/form", "1/R"))
        self.cb_form.setCurrentIndex(max(k, 0))
        self.cb_form.currentIndexChanged.connect(self._form_changed)
        row = QtWidgets.QHBoxLayout()
        row.setSpacing(10)
        row.addWidget(QtWidgets.QLabel("写法"))
        row.addWidget(self.cb_form, 1)
        card.add(row)
        card.add(muted(FORM_NOTE))
        row = QtWidgets.QHBoxLayout()
        row.setSpacing(10)
        self.bt_run = button("计算活化能", "primary", on_click=self.run)
        self.bt_save = button("导出结果…", on_click=lambda: self.save())
        self.bt_save.setEnabled(False)
        row.addWidget(self.bt_run, 1)
        row.addWidget(self.bt_save)
        card.add(row)
        left.addWidget(card)

        card = Card("Arrhenius 图")
        self.placeholder = muted("完成计算后，图会显示在这里", wrap=False)
        self.placeholder.setAlignment(Qt.AlignCenter)
        self.placeholder.setMinimumHeight(260)
        self.holder = QtWidgets.QVBoxLayout()
        self.holder.addWidget(self.placeholder, 1)
        card.add(self.holder, 1)
        right.addWidget(card, 1)
        card = Card("计算结果", "可选中复制")
        self.txt = QtWidgets.QPlainTextEdit("尚未计算。")
        self.txt.setObjectName("Result")
        self.txt.setReadOnly(True)
        self.txt.setFixedHeight(110)
        card.add(self.txt)
        right.addWidget(card)
        self.table.itemChanged.connect(self._stale)

    # ------------------------------------------------------------ 表格
    def _set_headers(self, names):
        self.table.setColumnCount(1 + len(names))
        self.table.setHorizontalHeaderLabels(["温度 (°C)"] + list(names))

    def names(self):
        return [self.table.horizontalHeaderItem(j).text() for j in range(1, self.table.columnCount())]

    def _add_column(self):
        self._set_headers(self.names() + [f"R{self.table.columnCount()}"])

    def _rename(self, col):
        if col < 1:
            return
        text, ok = QtWidgets.QInputDialog.getText(self, "改列名", "电阻名称：", text=self.names()[col - 1])
        if ok and text.strip():
            self.table.setHorizontalHeaderItem(col, QtWidgets.QTableWidgetItem(text.strip()))
            self._stale()

    def clear(self):
        self.table.clearContents()
        self.table.setRowCount(ROWS)
        self._source_note = ""
        self.banner.hide()
        self._stale()

    def eventFilter(self, obj, e):
        if obj is self.table and e.type() == QtCore.QEvent.KeyPress:
            if e.matches(QtGui.QKeySequence.Paste):
                self.paste(QtWidgets.QApplication.clipboard().text())
                return True
            if e.key() in (Qt.Key_Delete, Qt.Key_Backspace):
                for it in self.table.selectedItems():
                    it.setText("")
                return True
        return super().eventFilter(obj, e)

    def paste(self, text):
        """从当前单元格开始粘贴；第一行是文字时当作列名。"""
        lines = [ln.split("\t") for ln in text.replace("\r", "").split("\n") if ln.strip()]
        if not lines:
            return
        r0, c0 = max(self.table.currentRow(), 0), max(self.table.currentColumn(), 0)
        width = c0 + max(map(len, lines))
        while self.table.columnCount() < width:
            self._add_column()
        if any(_number(x) is None and x.strip() for x in lines[0]) and len(lines) > 1:
            for j, x in enumerate(lines.pop(0)):
                if c0 + j >= 1 and x.strip():
                    self.table.setHorizontalHeaderItem(c0 + j, QtWidgets.QTableWidgetItem(x.strip()))
        self.table.setRowCount(max(self.table.rowCount(), r0 + len(lines)))
        for i, ln in enumerate(lines):
            for j, x in enumerate(ln):
                self.table.setItem(r0 + i, c0 + j, QtWidgets.QTableWidgetItem(x.strip()))

    def set_data(self, temps, columns, tips=()):
        """temps：温度（不知道的为 None）；columns：{名称: [电阻]}；tips：每行的来源，作提示显示。"""
        self.table.blockSignals(True)
        self.table.clearContents()
        self._set_headers(list(columns))
        self.table.setRowCount(max(ROWS, len(temps)))
        for i, t in enumerate(temps):
            for j, v in enumerate([t] + [col[i] for col in columns.values()]):
                it = QtWidgets.QTableWidgetItem("" if v is None or not math.isfinite(v) else f"{v:.6g}")
                it.setToolTip(tips[i] if i < len(tips) else "")
                self.table.setItem(i, j, it)
        self.table.blockSignals(False)
        self._stale()

    def receive_fit(self, info):
        """接收 EIS 拟合页送来的电阻：dict(temps, columns, names)。"""
        self.set_data(info["temps"], info["columns"], info["names"])
        miss = sum(t is None for t in info["temps"])
        self._source_note = (
            f"已填入 EIS 拟合的 {len(info['temps'])} 条结果。" +
            (f"有 {miss} 条从文件名里认不出温度，<b>请在第一列填上</b>（鼠标停在格子上可以看到是哪个文件）。" if miss
             else "温度是从文件名里认的，<b>请核对第一列</b>。")
        )
        self.banner.show_message(
            self._source_note,
            "warn" if miss else "info", [("← 返回 EIS 拟合", self.back_to_fit.emit)])

    def _read(self):
        """返回 (温度, {名称: 电阻})。整行空的跳过；只填了一半或写了文字的报错。"""
        cell = lambda i, j: (self.table.item(i, j).text().strip() if self.table.item(i, j) else "")
        temps, cols = [], [[] for _ in self.names()]
        for i in range(self.table.rowCount()):
            texts = [cell(i, j) for j in range(self.table.columnCount())]
            if not any(texts):
                continue
            vals = [_number(x) for x in texts]
            for j, (x, v) in enumerate(zip(texts, vals)):
                if x and v is None:
                    raise ValueError(f"第 {i + 1} 行第 {j + 1} 列“{x}”不是数字。")
            if vals[0] is None:
                raise ValueError(f"第 {i + 1} 行没有填温度。")
            temps.append(vals[0])
            for col, v in zip(cols, vals[1:]):
                col.append(math.nan if v is None else v)
        return temps, cols

    # ------------------------------------------------------------ 计算
    def _stale(self, *_):
        """数据改了，旧结果不再对应。"""
        if self.results:
            self.results = []
            self.txt.setPlainText("数据或写法已改动，请重新计算。")
            self.bt_save.setEnabled(False)
            self._draw()

    def _form_changed(self, *_):
        self.settings.setValue("arrhenius/form", self.cb_form.currentData())
        if self.results:
            self.run()

    def run(self):
        from ...core import arrhenius
        try:
            temps, cols = self._read()
            pairs = [(n, c) for n, c in zip(self.names(), cols) if any(math.isfinite(v) for v in c)]
            if not pairs:
                raise ValueError("请先填写温度和电阻。")
            self.results = [arrhenius.fit_arrhenius(temps, c, n, self.cb_form.currentData()) for n, c in pairs]
        except ValueError as e:
            self._stale()
            return Msg.warn(self, str(e))
        lines = []
        for q in self.results:
            lines.append(f"{q.name}：Ea = {q.ea_text} kJ/mol（标准误差；95% 置信区间 ±{q.ea_ci95:.2g}），"
                         f"R² = {q.r2:.4f}，{len(q.t_c)} 个点")
            lines += [f"　⚠ {w}" for w in q.warnings]
        self.txt.setPlainText("\n".join(lines))
        self.bt_save.setEnabled(True)
        self._draw()
        self.status.emit("活化能：计算完成")

    def _draw(self):
        if self.canvas is None:
            if not self.results:
                return
            from matplotlib.backends.backend_qt5agg import FigureCanvasQTAgg
            from matplotlib.figure import Figure
            self.fig = Figure(figsize=(6, 2.8), dpi=100, tight_layout=True)
            self.canvas = FigureCanvasQTAgg(self.fig)
            self.canvas.setMinimumHeight(260)
            self.holder.addWidget(self.canvas, 1)
        self.canvas.setVisible(bool(self.results))
        self.placeholder.setVisible(not self.results)
        if not self.results:
            return
        import matplotlib
        from ...core import arrhenius
        from ...core.eisfit.export import apply_cjk_font
        c = theme.current()
        with matplotlib.rc_context({"axes.unicode_minus": False}):
            self.fig.clear()
            self.fig.patch.set_facecolor(c["card"])
            ax = self.fig.add_subplot(111)
            ax.set_facecolor(c["card"])
            arrhenius.draw(ax, self.results, (c["plot_pos"], c["plot_neg"], c["success"], c["warn"], c["danger"]))
            for sp in ax.spines.values():
                sp.set_color(c["border_strong"])
            ax.tick_params(colors=c["muted"])
            ax.xaxis.label.set_color(c["text"])
            ax.yaxis.label.set_color(c["text"])
            for t in ax.get_legend().get_texts():
                t.set_color(c["text"])
            apply_cjk_font(self.fig)
            self.canvas.draw()

    def redraw_figure(self):
        self._draw()

    def theme_changed(self):
        self._draw()

    def save(self, path=None):
        if not self.results:
            return Msg.warn(self, "请先计算。")
        if path is None:
            start = self.settings.value("arrhenius/dir", "") or self.settings.value("fit/last_dir", "") or os.path.expanduser("~")
            path, _ = QtWidgets.QFileDialog.getSaveFileName(self, "导出活化能结果", os.path.join(start, "活化能.xlsx"),
                                                            "Excel 文件 (*.xlsx)")
            if not path:
                return
        if not path.lower().endswith(".xlsx"):
            path += ".xlsx"
        self.settings.setValue("arrhenius/dir", os.path.dirname(path))
        from ...core import arrhenius
        try:
            out = arrhenius.export(path, self.results)
        except OSError as e:
            return Msg.error(self, f"保存失败，文件可能正在 Excel 里打开：\n{e}")
        self.banner.show_message(f"<b>导出完成</b>：{out[0]}，以及同名的 PNG 图", "success",
                                 [("打开所在文件夹", lambda: reveal_in_explorer(out[0]))])
        self.status.emit("活化能：已导出")

    # ------------------------------------------------------------ 工程保存 / 恢复
    def project_state(self, ref):
        ncol = self.table.columnCount()
        rows, tips = [], []
        last_nonempty = -1
        for i in range(self.table.rowCount()):
            row = [self.table.item(i, j).text().strip() if self.table.item(i, j) else "" for j in range(ncol)]
            tip = self.table.item(i, 0).toolTip() if self.table.item(i, 0) else ""
            if any(row) or tip:
                last_nonempty = i
            rows.append(row)
            tips.append(tip)
        rows = rows[:last_nonempty + 1]
        tips = tips[:last_nonempty + 1]
        if not rows and not self._source_note:
            return None
        return {
            "headers": self.names(),
            "rows": rows,
            "tips": tips,
            "source_note": self._source_note,
            "form": str(self.cb_form.currentData() or "1/R"),
        }

    def reset_project_state(self):
        self.table.blockSignals(True)
        self.table.clearContents()
        self._set_headers(["Rsei", "Rct"])
        self.table.setRowCount(ROWS)
        self.table.blockSignals(False)
        self._source_note = ""
        self.results = []
        self.txt.setPlainText("尚未计算。")
        self.bt_save.setEnabled(False)
        self.banner.hide()
        self.cb_form.blockSignals(True)
        k = self.cb_form.findData(self.settings.value("arrhenius/form", "1/R"))
        self.cb_form.setCurrentIndex(max(k, 0))
        self.cb_form.blockSignals(False)
        self._draw()

    def load_project_state(self, state, paths) -> list[str]:
        notes: list[str] = []
        self.reset_project_state()
        if not isinstance(state, dict):
            return notes

        form = state.get("form", "1/R")
        idx = self.cb_form.findData(form)
        self.cb_form.blockSignals(True)
        if idx >= 0:
            self.cb_form.setCurrentIndex(idx)
        else:
            self.cb_form.setCurrentIndex(0)
            notes.append("活化能：公式形式无效，已用默认")
        self.cb_form.blockSignals(False)

        headers = state.get("headers")
        if isinstance(headers, list) and headers and all(isinstance(h, str) and h.strip() for h in headers):
            col_names = [h.strip() for h in headers]
        else:
            col_names = ["Rsei", "Rct"]
            if headers is not None:
                notes.append("活化能：列名无效，已用默认")

        raw_rows = state.get("rows")
        raw_tips = state.get("tips") if isinstance(state.get("tips"), list) else []
        rows = raw_rows if isinstance(raw_rows, list) else []
        self.table.blockSignals(True)
        self._set_headers(col_names)
        self.table.setRowCount(max(ROWS, len(rows)))
        ncol = 1 + len(col_names)
        for i, row in enumerate(rows):
            if not isinstance(row, list):
                continue
            tip = str(raw_tips[i]) if i < len(raw_tips) and raw_tips[i] is not None else ""
            for j in range(min(ncol, len(row))):
                val = row[j]
                txt = "" if val is None else str(val)
                it = QtWidgets.QTableWidgetItem(txt)
                if tip:
                    it.setToolTip(tip)
                self.table.setItem(i, j, it)
        self.table.blockSignals(False)

        src_note = state.get("source_note")
        if isinstance(src_note, str) and src_note.strip():
            self._source_note = src_note
            self.banner.show_message(self._source_note, "info")
        return notes


def _number(text):
    try:
        v = float(text.strip().replace("−", "-"))
    except ValueError:
        return None
    return v if math.isfinite(v) else None
