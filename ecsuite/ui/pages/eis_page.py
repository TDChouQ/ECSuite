# -*- coding: utf-8 -*-
"""原位 EIS 分段页（支持东华 xlsx/xls/txt/csv 与辰华 CHI 文件夹，含与 DRT 的联动）。"""
import os
from dataclasses import replace
from pathlib import Path

from PyQt5 import QtCore, QtWidgets

from ..instrument import instrument_label, normalize_instrument
from ..widgets import (Page, Card, PathEdit, Switch, Banner, LogView, log_card,
                       button, set_kind, muted, hline, Msg, reveal_in_explorer)
from ..workers import FuncWorker

SIGN_CHOICES = [("自动判断", "auto"), ("保持不变", "keep"), ("取反（数据存的是 −Z″）", "flip")]
DONGHUA_EXTS = (".xlsx", ".xls", ".txt", ".csv")
PART_CHOICES = [("自动判断", "auto"), ("只有放电", "discharge"), ("只有充电", "charge"), ("只有活化 / 开路", "initial")]


def _folder_has_chi_eis(folder: Path) -> bool:
    from ...core import chi_io
    for p in folder.glob("*.txt"):
        try:
            if chi_io.parse_chi_header(p).get("technique") == "A.C. Impedance":
                return True
        except Exception:
            continue
    return False


def _folder_first_donghua_file(folder: Path):
    from ...core import readers
    for p in sorted(folder.iterdir()):
        if p.is_file() and p.suffix.lower() in DONGHUA_EXTS:
            try:
                if readers.detect_format(p) == "donghua":
                    return p
            except Exception:
                continue
    return None


def result_base(path, opts):
    from ...core.pipeline import result_base as rb
    return rb(path, opts)


class PartsTable(QtWidgets.QTableWidget):
    """分几次测的数据清单：按测量先后排列，每份单独设“测了什么”和初始段数。"""
    changed = QtCore.pyqtSignal()

    def __init__(self, default_initial=lambda: 2):
        super().__init__(0, 4)
        # [{path, direction, initial}]；initial 为 None 表示用户没改过，按所在位置取默认值（见 initial_of）
        self.parts = []
        self.default_initial = default_initial
        self.mode, self.exts = "file", DONGHUA_EXTS
        self.setHorizontalHeaderLabels(["先后", "数据", "测了什么", "初始段数"])
        self.verticalHeader().setVisible(False)
        self.setSelectionBehavior(QtWidgets.QAbstractItemView.SelectRows)
        self.setSelectionMode(QtWidgets.QAbstractItemView.SingleSelection)
        self.setEditTriggers(QtWidgets.QAbstractItemView.NoEditTriggers)
        hh = self.horizontalHeader()
        hh.setSectionResizeMode(0, QtWidgets.QHeaderView.ResizeToContents)
        hh.setSectionResizeMode(1, QtWidgets.QHeaderView.Stretch)
        for c, w in ((2, 170), (3, 96)):
            hh.setSectionResizeMode(c, QtWidgets.QHeaderView.Fixed)
            self.setColumnWidth(c, w)
        self.verticalHeader().setDefaultSectionSize(40)
        self.setFixedHeight(168)
        self.setAcceptDrops(True)

    def accepts(self, p):
        if self.mode == "dir":
            return os.path.isdir(p)
        return os.path.isfile(p) and p.lower().endswith(self.exts)

    def initial_of(self, r):
        """第 r 行的初始段数。没手动改过时：第一份用页面上的初始段数，后面几份为 0（活化一般只在第一份里做）。"""
        v = self.parts[r]["initial"]
        if v is not None:
            return v
        return int(self.default_initial()) if r == 0 else 0

    def add_paths(self, paths):
        """加入几份数据；已经在清单里的跳过。返回跳过的名字。"""
        skipped = []
        have = {os.path.normcase(os.path.abspath(x["path"])) for x in self.parts}
        for p in paths:
            p = os.path.normpath(p)
            key = os.path.normcase(os.path.abspath(p))
            if key in have or not self.accepts(p):
                skipped.append(os.path.basename(p))
                continue
            have.add(key)
            self.parts.append(dict(path=p, direction="auto", initial=None))
        self._rebuild(len(self.parts) - 1)
        return skipped

    def clear_parts(self):
        self.parts = []
        self._rebuild(-1)

    def remove_current(self):
        r = self.currentRow()
        if 0 <= r < len(self.parts):
            self.parts.pop(r)
            self._rebuild(min(r, len(self.parts) - 1))

    def move_current(self, step):
        r, t = self.currentRow(), self.currentRow() + step
        if 0 <= r < len(self.parts) and 0 <= t < len(self.parts):
            self.parts[r], self.parts[t] = self.parts[t], self.parts[r]
            self._rebuild(t)

    def refresh(self):
        self._rebuild(self.currentRow())

    def _rebuild(self, select):
        self.setRowCount(0)
        self.setRowCount(len(self.parts))
        for r, part in enumerate(self.parts):
            it = QtWidgets.QTableWidgetItem(str(r + 1))
            it.setTextAlignment(QtCore.Qt.AlignCenter)
            self.setItem(r, 0, it)
            it = QtWidgets.QTableWidgetItem(os.path.basename(part["path"]))
            it.setToolTip(part["path"])
            self.setItem(r, 1, it)
            cb = QtWidgets.QComboBox()
            for text, key in PART_CHOICES:
                cb.addItem(text, key)
            cb.setCurrentIndex(cb.findData(part["direction"]))
            sp = QtWidgets.QSpinBox()
            sp.setRange(0, 99)
            sp.setValue(self.initial_of(r))
            sp.setEnabled(part["direction"] != "initial")

            def on_dir(_i, part=part, cb=cb, sp=sp):
                part["direction"] = cb.currentData()
                sp.setEnabled(part["direction"] != "initial")
                self.changed.emit()

            def on_init(v, part=part):
                part["initial"] = v
                self.changed.emit()
            cb.currentIndexChanged.connect(on_dir)
            sp.valueChanged.connect(on_init)
            self.setCellWidget(r, 2, cb)
            self.setCellWidget(r, 3, sp)
        if 0 <= select < len(self.parts):
            self.selectRow(select)
        self.changed.emit()

    def sources(self):
        from ...core.eis_split import SplitSource
        return [SplitSource(x["path"], self.initial_of(r), x["direction"]) for r, x in enumerate(self.parts)]

    # 拖放
    def _drop_paths(self, mime):
        return [p for p in (u.toLocalFile() for u in mime.urls()) if p and self.accepts(p)]

    def dragEnterEvent(self, e):
        if e.mimeData().hasUrls() and self._drop_paths(e.mimeData()):
            e.acceptProposedAction()

    def dragMoveEvent(self, e):
        if e.mimeData().hasUrls():
            e.acceptProposedAction()

    def dropEvent(self, e):
        paths = self._drop_paths(e.mimeData())
        if paths:
            self.add_paths(paths)
            e.acceptProposedAction()


class EISPage(Page):
    send_to_drt = QtCore.pyqtSignal(dict)       # 分段结果已写成 DRT 输入文件夹
    send_to_fit = QtCore.pyqtSignal(dict)       # 分段结果送入 EIS 拟合页面
    goto_drt = QtCore.pyqtSignal()              # “修改参数”
    request_switch_instrument = QtCore.pyqtSignal(str)

    def __init__(self, settings, drt_params_provider, origin_provider=lambda: False, instrument="donghua"):
        super().__init__("原位 EIS 分段",
                         "读取东华工作站导出的原位 EIS 数据（.xlsx / .xls / .txt / .csv），"
                         "按 Segment 自动分段，按电位分为 initial / charge / discharge。分段结果可以直接送去做 DRT。")
        self.settings = settings
        self.instrument = normalize_instrument(instrument)
        self.drt_params_provider = drt_params_provider     # () -> (DRTParams, 说明文字)；参数无效时抛 ValueError
        self.origin_provider = origin_provider             # () -> 是否同时输出 Origin 脚本
        self.drt_core = None
        self.worker = None
        self.last = None            # 上一次分段的结果（segments、excel、out_dir、zip_path、is_chi）
        self.last_zip = None

        self.banner = Banner()
        self.body.addWidget(self.banner)

        # 文件 / 文件夹
        card = Card("文件", "可以把文件 / 文件夹直接拖到输入框里")
        self.lb_in = QtWidgets.QLabel("输入数据文件")
        self.ed_in = PathEdit("file", DONGHUA_EXTS, "东华工作站导出的原位 EIS 数据（.xlsx / .xls / .txt / .csv）")
        self.bt_in = button("选择文件…", on_click=self._pick_in, min_width=108)
        self.ed_out = PathEdit("dir", placeholder="结果保存到这个文件夹")
        self.ed_in.textChanged.connect(self._on_in_changed)
        g = QtWidgets.QGridLayout()
        g.setHorizontalSpacing(10)
        g.setVerticalSpacing(8)
        self.in_row = (self.lb_in, self.ed_in, self.bt_in)
        g.addWidget(self.lb_in, 0, 0)
        g.addWidget(self.ed_in, 0, 1)
        g.addWidget(self.bt_in, 0, 2)
        g.addWidget(QtWidgets.QLabel("输出文件夹"), 1, 0)
        g.addWidget(self.ed_out, 1, 1)
        g.addWidget(button("选择文件夹…", on_click=self._pick_out, min_width=108), 1, 2)
        g.setColumnStretch(1, 1)
        # 分几次测的数据
        self.sw_multi = Switch("数据分几次测（如先测活化 + 放电，再测充电），按顺序合并成一套", False)
        self.sw_multi.setToolTip("电位点太多、仪器一个方法装不下时，常把充电和放电分成两次测。\n"
                                 "打开后把几份数据按测量先后加进清单，合并后一起分段、做 DRT 和拟合。")
        card.add(self.sw_multi)
        self.parts_box = QtWidgets.QWidget()
        pl = QtWidgets.QVBoxLayout(self.parts_box)
        pl.setContentsMargins(0, 0, 0, 0)
        pl.setSpacing(8)
        self.parts = PartsTable(lambda: self.sp_init.value())
        pl.addWidget(self.parts)
        row = QtWidgets.QHBoxLayout(); row.setSpacing(8)
        self.bt_part_add = button("添加…", on_click=self._pick_parts, min_width=84)
        self.bt_part_del = button("移除", on_click=self.parts.remove_current)
        self.bt_part_up = button("上移", on_click=lambda: self.parts.move_current(-1))
        self.bt_part_down = button("下移", on_click=lambda: self.parts.move_current(1))
        self.bt_part_clear = button("清空", on_click=self.parts.clear_parts)
        for b in (self.bt_part_add, self.bt_part_del, self.bt_part_up, self.bt_part_down, self.bt_part_clear):
            row.addWidget(b)
        row.addWidget(muted("按测量先后排列，可以把文件拖进清单", wrap=False), 1)
        pl.addLayout(row)
        card.add(self.parts_box)
        card.add(g)
        self.parts_box.hide()
        self.body.addWidget(card)

        two = QtWidgets.QHBoxLayout()
        two.setSpacing(12)
        self.body.addLayout(two)

        # 导出选项（与原 ECTools 相同）
        card = Card("导出选项")
        row = QtWidgets.QHBoxLayout(); row.setSpacing(10)
        self.sp_init = QtWidgets.QSpinBox(); self.sp_init.setRange(0, 99); self.sp_init.setValue(2)
        self.sp_init.setFixedWidth(84)
        row.addWidget(QtWidgets.QLabel("初始段数"))
        row.addWidget(self.sp_init)
        self.lb_init = muted("", wrap=False)
        row.addWidget(self.lb_init, 1)
        card.add(row)
        card.add(hline())
        self.sw_three = Switch("仅导出三列（Freq / Zre / Zim）且不包含标题行", False)
        card.add(self.sw_three)
        self.sw_freq = Switch("额外导出：仅保留 Freq ≥ 阈值 的三列 txt", True)
        card.add(self.sw_freq)
        self.sw_neg = Switch("额外导出：去掉 Freq，第三列乘 −1", True)
        card.add(self.sw_neg)
        row = QtWidgets.QHBoxLayout(); row.setSpacing(10)
        self.ed_th = QtWidgets.QLineEdit("0.1"); self.ed_th.setFixedWidth(84)
        row.addWidget(QtWidgets.QLabel("频率阈值 (Hz)"))
        row.addWidget(self.ed_th)
        row.addWidget(muted("默认 0.1", wrap=False), 1)
        card.add(row)
        self.lb_extra = muted("两项额外导出仅在“仅导出三列”打开时生效")
        card.add(self.lb_extra)
        card._lay.addStretch(1)
        two.addWidget(card, 1)
        self.sw_three.toggled.connect(self._sync_enabled)

        # DRT 联动
        card = Card("DRT 联动", "分段结果直接做弛豫时间分布分析")
        row = QtWidgets.QHBoxLayout(); row.setSpacing(10)
        self.cb_sign = QtWidgets.QComboBox()
        for text, key in SIGN_CHOICES:
            self.cb_sign.addItem(text, key)
        self.cb_sign.setToolTip("DRT 需要保留物理符号的 Z″（容抗弧为负）。\n自动判断：绝大多数点为正时认为数据存的是 −Z″，导出时取反。")
        row.addWidget(QtWidgets.QLabel("虚部符号"))
        row.addWidget(self.cb_sign, 1)
        card.add(row)
        self.sw_drt_freq = Switch("DRT 输入只保留 Freq ≥ 阈值 的点", False)
        self.sw_drt_freq.setToolTip("低频点受扩散 / 漂移影响大时可以打开，阈值用左边的“频率阈值”。")
        card.add(self.sw_drt_freq)
        card.add(hline())
        row = QtWidgets.QHBoxLayout(); row.setSpacing(6)
        self.lb_params = muted("")
        row.addWidget(self.lb_params, 1)
        row.addWidget(button("修改参数", "link", on_click=self.goto_drt.emit))
        card.add(row)
        self.bt_send = button("拆分并送入 DRT 页面", "accent-outline", on_click=self.run_send,
                              tip="照常导出分段 ZIP，同时生成 DRT 输入文件夹，并跳到 DRT 页面，由你确认参数后开始")
        self.bt_send_fit = button("拆分并送入拟合", "accent-outline", on_click=self.run_send_fit,
                                  tip="照常导出分段 ZIP，同时生成含清单的输入文件夹，并跳到 EIS 拟合页面")
        self.bt_one = button("一键拆分 + DRT", "accent-outline", on_click=self.run_one_click,
                             tip="用 DRT 页面当前的参数，一次完成分段和 DRT，得到一个总压缩包")
        row = QtWidgets.QHBoxLayout(); row.setSpacing(10)
        row.addWidget(self.bt_send, 1)
        row.addWidget(self.bt_send_fit, 1)
        card._lay.addStretch(1)
        card.add(row)
        card.add(self.bt_one)
        two.addWidget(card, 1)

        # 运行
        row = QtWidgets.QHBoxLayout(); row.setSpacing(12)
        self.pbar = QtWidgets.QProgressBar(); self.pbar.setRange(0, 1); self.pbar.setValue(0)
        self.bt_run = button("开始拆分并导出 ZIP", "primary", on_click=self.run_split, min_width=170)
        row.addWidget(self.pbar, 1)
        row.addWidget(self.bt_run)
        self.body.addLayout(row)

        self.log = LogView()
        self.body.addWidget(log_card(self.log), 1)

        self.sw_multi.toggled.connect(self._on_multi)
        self.parts.changed.connect(self._on_parts_changed)
        self._multi_seed = ""                  # 上次打开“分几次测”时输入框里的数据
        self._load_settings()
        self._on_multi(False)
        self._sync_enabled()
        self.set_drt_core(None)
        self.refresh_params_summary()
        self.set_instrument(self.instrument)

    # ---------- 仪器切换
    def set_instrument(self, name):
        old, self.instrument = self.instrument, normalize_instrument(name)
        self.parts.mode = "dir" if self.instrument == "chi" else "file"
        if old != self.instrument:
            self.parts.clear_parts()               # 东华的文件和辰华的文件夹不能混在一起
        self.bt_part_add.setText("添加文件夹…" if self.instrument == "chi" else "添加文件…")
        if self.instrument == "chi":
            self.lb_desc.setText(
                "读取辰华（CHI）原位 EIS 数据文件夹（多个 .txt），自动按文件名标签或时间排序，"
                "按电位分为 initial / charge / discharge。结果可以直接送去做 DRT。"
            )
            self.lb_in.setText("辰华 EIS 文件夹")
            self.ed_in.mode = "dir"
            self.ed_in.exts = ()
            self.ed_in.setPlaceholderText("选择辰华原位 EIS 数据文件夹（内含多个 A.C. Impedance .txt）")
            self.bt_in.setText("选择文件夹…")
            self._preview_chi_folder()
        else:
            self.lb_desc.setText(
                "读取东华工作站导出的原位 EIS 数据（.xlsx / .xls / .txt / .csv），"
                "按 Segment 自动分段，按电位分为 initial / charge / discharge。分段结果可以直接送去做 DRT。"
            )
            self.lb_in.setText("输入数据文件")
            self.ed_in.mode = "file"
            self.ed_in.exts = DONGHUA_EXTS
            self.ed_in.setPlaceholderText("东华工作站导出的原位 EIS 数据（.xlsx / .xls / .txt / .csv）")
            self.bt_in.setText("选择文件…")

    # ---------- 设置
    def _load_settings(self):
        s = self.settings
        self.ed_out.setText(s.value("eis/out_dir", ""))
        self._out_auto = not self.ed_out.text()
        self.sw_three.setChecked(s.value("eis/only_three", False, type=bool))
        self.sp_init.setValue(s.value("eis/initial_count", 2, type=int))
        self.sw_freq.setChecked(s.value("eis/freq_filter", True, type=bool))
        self.sw_neg.setChecked(s.value("eis/no_freq_neg", True, type=bool))
        self.ed_th.setText(s.value("eis/threshold", "0.1"))
        self.sw_drt_freq.setChecked(s.value("eis/drt_freq", False, type=bool))
        i = self.cb_sign.findData(s.value("eis/zim_sign", "auto"))
        self.cb_sign.setCurrentIndex(max(i, 0))

    def _save_settings(self):
        s = self.settings
        in_p = self.parts.parts[0]["path"] if self.sw_multi.isChecked() and self.parts.parts else self.ed_in.path()
        s.setValue("eis/out_dir", self.ed_out.path())
        s.setValue("eis/last_dir", in_p if os.path.isdir(in_p) else os.path.dirname(in_p))
        s.setValue("eis/only_three", self.sw_three.isChecked())
        s.setValue("eis/initial_count", self.sp_init.value())
        s.setValue("eis/freq_filter", self.sw_freq.isChecked())
        s.setValue("eis/no_freq_neg", self.sw_neg.isChecked())
        s.setValue("eis/threshold", self.ed_th.text())
        s.setValue("eis/drt_freq", self.sw_drt_freq.isChecked())
        s.setValue("eis/zim_sign", self.cb_sign.currentData())

    def _sync_enabled(self, *_):
        on = self.sw_three.isChecked()
        self.sw_freq.setEnabled(on)
        self.sw_neg.setEnabled(on)

    def set_drt_core(self, core):
        self.drt_core = core
        self.bt_one.setEnabled(core is not None and not self._busy())
        self.bt_one.setText("一键拆分 + DRT" if core is not None else "一键拆分 + DRT（计算模块加载中…）")

    def refresh_params_summary(self):
        try:
            _, text = self.drt_params_provider()
            self.lb_params.setText("DRT 参数：" + text)
        except ValueError as e:
            self.lb_params.setText(f"DRT 参数有误：{e}")

    # ---------- 分几次测的数据
    def _on_multi(self, on):
        for w in self.in_row:
            w.setVisible(not on)
        self.parts_box.setVisible(on)
        self.sp_init.setEnabled(not on)
        self.lb_init.setText("分几次测时，在上面的清单里每份单独设" if on else "前 N 段归入 initial 文件夹（无标签时生效）")
        if on:
            p = self.ed_in.path()
            if p and p != self._multi_seed:            # 输入框换成了新的数据：清单从它重新开始
                have = [os.path.normcase(os.path.abspath(x["path"])) for x in self.parts.parts]
                if os.path.normcase(os.path.abspath(p)) not in have:
                    self.parts.clear_parts()
                    self.parts.add_paths([p])
            self._multi_seed = p
            self.parts.refresh()                       # 页面上的初始段数可能改过

    def _on_parts_changed(self):
        if self.parts.parts and getattr(self, "_out_auto", False):
            self.ed_out.setText(os.path.dirname(self.parts.parts[0]["path"]))

    def _pick_parts(self):
        last = self.parts.parts[-1]["path"] if self.parts.parts else ""
        start = os.path.dirname(last) or self.settings.value("eis/last_dir", "")
        if self.instrument == "chi":
            p = QtWidgets.QFileDialog.getExistingDirectory(self, "选择辰华原位 EIS 数据文件夹", start)
            paths = [p] if p else []
        else:
            paths, _ = QtWidgets.QFileDialog.getOpenFileNames(
                self, "选择原位 EIS 数据文件（可多选）", start,
                "东华 EIS 数据 (*.xlsx *.xls *.txt *.csv);;所有文件 (*.*)")
        if paths:
            skipped = self.parts.add_paths(paths)
            if skipped:
                Msg.warn(self, "这些已经在清单里或类型不对，没有加入：\n" + "\n".join(skipped))

    def _check_parts(self):
        """分几次测时的检查。通过时返回第一份的路径，否则提示并返回 None。"""
        from ...core import readers
        parts = self.parts.parts
        chi = self.instrument == "chi"
        if not parts:
            Msg.warn(self, "清单是空的，请先添加数据。")
            return None
        for k, x in enumerate(parts, start=1):
            p = Path(x["path"])
            if not (p.is_dir() if chi else p.is_file()):
                Msg.warn(self, f"第 {k} 份数据不存在：{p}")
                return None
            good = _folder_has_chi_eis(p) if chi else readers.detect_format(p) != "chi"
            if not good:
                Msg.warn(self, f"第 {k} 份（{p.name}）" + ("里没有辰华交流阻抗（A.C. Impedance）数据。" if chi else
                                                  "是辰华数据，请在侧边栏切换到辰华，再按文件夹添加。"))
                return None
        if len(parts) == 1 and not Msg.ask(self, "清单里只有 1 份数据，只处理这一份吗？"):
            return None
        # 活化谱出现在后面几份、第一份却没有：多半是先后排反了
        src = self.parts.sources()
        late = [k for k, s in enumerate(src[1:], start=2) if s.direction != "initial" and s.initial_count > 0]
        if late and src[0].direction != "initial" and src[0].initial_count == 0:
            if not Msg.ask(self, f"第 1 份的初始段数是 0，第 {'、'.join(map(str, late))} 份却有初始段。\n"
                                 "清单要按测量先后排列，活化一般在第 1 份里。确定这样处理吗？"):
                return None
        return Path(parts[0]["path"])

    # ---------- 选择与 CHI 预览
    def _on_in_changed(self, _):
        p = self.ed_in.path()
        if getattr(self, "_out_auto", False):
            if os.path.isfile(p):
                self.ed_out.setText(os.path.dirname(p))
            elif os.path.isdir(p):
                parent = os.path.dirname(p)
                self.ed_out.setText(parent if parent and parent != p else p)
        if self.instrument == "chi" and os.path.isdir(p):
            self._preview_chi_folder()

    def _preview_chi_folder(self):
        p = self.ed_in.path()
        if not p or not os.path.isdir(p) or self._busy():
            return
        try:
            from ...core import chi_io
            notes = []
            segs = chi_io.load_chi_eis_folder(Path(p), initial_count=self.sp_init.value(), log_fn=notes.append)
        except Exception:
            return
        self.log.clear()
        if not segs:
            self.log.append(f"[预览] {p} 中未检测到辰华交流阻抗（A.C. Impedance）文件。")
            for line in notes:
                self.log.append("  " + line)
            return
        self.log.append(f"[预览] 共检测到 {len(segs)} 条辰华 EIS 谱（{Path(p).name}）：")
        self.log.append(f"{'序号':<4}  {'文件名':<24}  {'电位(V)':>9}  {'分组'}")
        for s in segs:
            self.log.append(f"{s.index:<4d}  {s.sheet:<24}  {s.voltage:>9.4f}  {s.group}")

    def _pick_in(self):
        cur = self.ed_in.path()
        start = (cur if os.path.isdir(cur) else os.path.dirname(cur)) or self.settings.value("eis/last_dir", "")
        if self.instrument == "chi":
            p = QtWidgets.QFileDialog.getExistingDirectory(self, "选择辰华原位 EIS 数据文件夹", start)
        else:
            p, _ = QtWidgets.QFileDialog.getOpenFileName(
                self, "选择原位 EIS 数据文件", start,
                "东华 EIS 数据 (*.xlsx *.xls *.txt *.csv);;所有文件 (*.*)",
            )
        if p:
            self.ed_in.setText(os.path.normpath(p))

    def _pick_out(self):
        d = QtWidgets.QFileDialog.getExistingDirectory(self, "选择输出文件夹", self.ed_out.path())
        if d:
            self._out_auto = False
            self.ed_out.setText(os.path.normpath(d))

    # ---------- 公共
    def _busy(self):
        return bool(self.worker and self.worker.isRunning())

    def options(self):
        from ...core.pipeline import SplitOptions
        try:
            th = float(self.ed_th.text())
        except Exception:
            th = 0.1                                   # 频率阈值解析失败时用默认 0.1（与原版一致）
        return SplitOptions(
            only_three=self.sw_three.isChecked(), initial_count=self.sp_init.value(), freq_threshold=th,
            enable_freq_filter=self.sw_freq.isChecked(), enable_no_freq_neg_zim=self.sw_neg.isChecked(),
            drt_use_freq_min=self.sw_drt_freq.isChecked(), zim_sign=self.cb_sign.currentData(),
            sources=self.parts.sources() if self.sw_multi.isChecked() else [])

    def _check_inputs(self):
        in_path, out_dir = self.ed_in.path(), self.ed_out.path()
        if self.sw_multi.isChecked():
            p = self._check_parts()
            if p is None:
                return None
            if not out_dir:
                Msg.warn(self, "请先选择输出文件夹。")
                return None
            self._save_settings()
            return p, Path(out_dir)
        if not in_path:
            msg = "请先选择辰华原位 EIS 数据文件夹。" if self.instrument == "chi" else "请先选择输入Excel文件。"
            Msg.warn(self, msg)
            return None
        if not out_dir:
            Msg.warn(self, "请先选择输出文件夹。")
            return None

        from ...core import readers
        p = Path(in_path)

        if self.instrument == "chi":
            if p.is_file():
                fmt = readers.detect_format(p)
                if fmt == "donghua":
                    if not Msg.ask_switch(self, "这像是东华数据，要切换到东华吗？"):
                        return None
                    self.request_switch_instrument.emit("donghua")
                else:
                    Msg.warn(self, f"请选择文件夹而非单个文件：{in_path}")
                    return None
            elif not p.is_dir():
                Msg.warn(self, f"文件夹不存在：{in_path}")
                return None
            else:
                if not _folder_has_chi_eis(p):
                    dh = _folder_first_donghua_file(p)
                    if dh is not None:
                        if not Msg.ask_switch(
                            self,
                            f"该文件夹中没有辰华交流阻抗数据，但检测到东华数据文件（{dh.name}），要切换到东华吗？",
                        ):
                            return None
                        self.request_switch_instrument.emit("donghua")
                        self.ed_in.setText(str(dh))
                        p = dh
                    else:
                        err = f"文件夹 {p.name} 中未找到辰华交流阻抗（A.C. Impedance）数据文件。"
                        Msg.error(self, err)
                        self.banner.show_message(f"<b>没有完成</b>：{err}", "error")
                        return None
        else:
            if p.is_dir():
                if _folder_has_chi_eis(p):
                    if not Msg.ask_switch(self, "这像是辰华数据文件夹，要切换到辰华吗？"):
                        return None
                    self.request_switch_instrument.emit("chi")
                else:
                    Msg.warn(self, f"文件不存在：{in_path}")
                    return None
            elif not p.is_file():
                Msg.warn(self, f"文件不存在：{in_path}")
                return None
            else:
                fmt = readers.detect_format(p)
                if fmt == "chi":
                    if not Msg.ask_switch(self, "这像是辰华数据，要切换到辰华吗？"):
                        return None
                    self.request_switch_instrument.emit("chi")
                    p = p.parent
                    self.ed_in.setText(str(p))

        self._save_settings()
        return p, Path(out_dir)

    def _start(self, job, on_done, label, stoppable=False):
        self.banner.hide()
        self.log.clear()
        self.pbar.setRange(0, 0)
        for b in (self.bt_run, self.bt_send, self.bt_send_fit, self.bt_one):
            b.setEnabled(False)
        self._stop_btn = None
        if stoppable:
            self._stop_btn = self.bt_one
            self.bt_one.setEnabled(True)
            self.bt_one.setText("停止")
            set_kind(self.bt_one, "danger")
        self.status.emit(f"原位 EIS：{label}…")
        self.worker = FuncWorker(job, self, quiet_errors=(ValueError, FileExistsError, InterruptedError))
        self.worker.log.connect(self.log.append)
        self.worker.progress.connect(lambda d, t: (self.pbar.setRange(0, max(t, 1)), self.pbar.setValue(d)))
        self.worker.done.connect(on_done)
        self.worker.error.connect(self._error)
        self.worker.finished.connect(self._finished)
        self.worker.start()

    def _error(self, msg):
        self.pbar.setRange(0, 1); self.pbar.setValue(0)
        self.status.emit("原位 EIS：出错")
        self.notify.emit("原位 EIS 没有完成", msg, False)
        self.banner.show_message(f"<b>没有完成</b>：{msg}", "error")

    def _finished(self):
        if self.pbar.maximum() == 0:
            self.pbar.setRange(0, 1)
        self.bt_run.setEnabled(True)
        self.bt_send.setEnabled(True)
        self.bt_send_fit.setEnabled(True)
        set_kind(self.bt_one, "accent-outline")
        self.set_drt_core(self.drt_core)

    def _log_header(self, in_path, target, o):
        kind_label = "输入文件夹（辰华）" if self.instrument == "chi" else "输入文件"
        if o.sources:
            names = {key: text for text, key in PART_CHOICES}
            src = ["数据清单（按测量先后）："] + [
                f"  第 {k} 份：{s.path}（{names[s.direction]}，初始段数 {s.initial_count}）"
                for k, s in enumerate(o.sources, start=1)]
        else:
            src = [f"{kind_label}：{in_path}", f"初始段数：{o.initial_count}"]
        return src + [f"输出压缩包：{target}", f"仅导出三列：{o.only_three}", f"频率阈值：{o.freq_threshold} Hz",
                f"额外导出 Freq≥阈值：{o.enable_freq_filter}，额外导出去掉Freq且第三列乘-1：{o.enable_no_freq_neg_zim}",
                "-" * 40]

    # ---------- 1) 只拆分
    def run_split(self):
        if self._busy():
            return
        chk = self._check_inputs()
        if not chk:
            return
        in_path, out_dir = chk
        is_chi = self.instrument == "chi"
        o = self.options()
        base_name = result_base(in_path, o)
        zip_path = out_dir / f"{base_name}_eis_txt.zip"
        header = self._log_header(in_path, zip_path, o)

        def job(log, progress, should_stop):
            from ...core import eis_split, pipeline
            for line in header:
                log(line)
            out_dir.mkdir(parents=True, exist_ok=True)
            segs = pipeline.load_segments(in_path, o, log, is_chi)
            if is_chi or o.sources:
                for s in segs:
                    log(f"  #{s.index:02d} {s.sheet}  E={s.voltage:.4f}V  [{s.group}]")
            n = 0
            if segs:
                n = eis_split.write_split_zip(segs, zip_path, log, o.only_three, o.freq_threshold,
                                              o.enable_freq_filter, o.enable_no_freq_neg_zim)
            return dict(n=n, segments=segs, excel=in_path, out_dir=out_dir, zip_path=str(zip_path),
                        is_chi=is_chi, counts=eis_split.group_counts(segs), sources=o.sources)

        self._start(job, self._split_done, "拆分中")

    def _split_done(self, res):
        self.pbar.setRange(0, 1); self.pbar.setValue(1)
        if res["n"] <= 0:
            self.last = None
            self.status.emit("原位 EIS：没有导出任何文件")
            return self.banner.show_message("未导出任何文件（可能未识别到 Segment 或数据为空）。", "error")
        self.last, self.last_zip = res, res["zip_path"]
        c = res["counts"]
        self.status.emit(f"原位 EIS：拆分完成，共 {len(res['segments'])} 段")
        self.notify.emit("原位 EIS 拆分完成", f"共 {len(res['segments'])} 段，已保存 {os.path.basename(res['zip_path'])}", True)
        self.banner.show_message(
            f"<b>拆分完成</b>：共 {len(res['segments'])} 段（initial {c['initial']} / charge {c['charge']} / "
            f"discharge {c['discharge']}），已写入 {res['n']} 个 txt 和 summary.csv 到 {res['zip_path']}",
            "success",
            [("把这次结果送入 DRT →", self.send_last),
             ("送入拟合 →", self.send_last_to_fit),
             ("打开所在文件夹", lambda: reveal_in_explorer(self.last_zip))])

    # ---------- 2) 拆分并送入 DRT 页面
    def run_send(self):
        if self._busy():
            return
        chk = self._check_inputs()
        if not chk:
            return
        in_path, out_dir = chk
        is_chi = self.instrument == "chi"
        o = self.options()
        base_name = result_base(in_path, o)
        header = self._log_header(in_path, out_dir / f"{base_name}_eis_txt.zip", o)

        def job(log, progress, should_stop):
            from ...core import pipeline
            for line in header:
                log(line)
            if is_chi:
                r = pipeline.chi_folder_to_drt_input(in_path, out_dir, o, log)
            else:
                r = pipeline.split_to_drt_input(in_path, out_dir, o, log)
            r.update(excel=in_path, out_dir=out_dir, is_chi=is_chi, sources=o.sources)
            return r

        self._start(job, self._send_done, "拆分并准备 DRT 输入")

    def send_last(self):
        """把上一次拆分的结果送入 DRT（不重新读文件）。"""
        if self._busy() or not self.last:
            return
        last = self.last
        o = replace(self.options(), sources=last.get("sources") or [])     # 名字和来源跟着那次拆分走
        is_chi = bool(last.get("is_chi"))

        def job(log, progress, should_stop):
            from ...core import pipeline
            if is_chi:
                r = pipeline.chi_folder_to_drt_input(last["excel"], last["out_dir"], o, log,
                                                     segments=last["segments"])
            else:
                r = pipeline.split_to_drt_input(last["excel"], last["out_dir"], o, log,
                                                segments=last["segments"])
            r.update(excel=last["excel"], out_dir=last["out_dir"], zip_path=last["zip_path"], is_chi=is_chi,
                     sources=o.sources)
            return r

        self._start(job, self._send_done, "准备 DRT 输入")

    def _send_done(self, res):
        self.pbar.setRange(0, 1); self.pbar.setValue(1)
        self.last = dict(segments=res["segments"], excel=res["excel"], out_dir=res["out_dir"],
                         zip_path=res.get("zip_path"), is_chi=res.get("is_chi", False),
                         sources=res.get("sources") or [])
        self.last_zip = res.get("zip_path")
        g = res["by_group"]
        self.status.emit(f"原位 EIS：已送入 DRT，共 {res['count']} 条谱")
        self.notify.emit("已送入 DRT", f"共 {res['count']} 条谱，确认参数后点“开始处理”", True)
        self.banner.show_message(
            f"<b>已送入 DRT 页面</b>：{res['count']} 条谱（initial {g['initial']} / charge {g['charge']} / "
            f"discharge {g['discharge']}），DRT 输入文件夹：{res['drt_dir']}", "success")
        self.send_to_drt.emit(dict(drt_dir=res["drt_dir"], source=self._source_text(res),
                                   count=res["count"], by_group=g, skipped=res["skipped"]))

    @staticmethod
    def _source_text(res):
        src = res.get("sources") or []
        return " + ".join(os.path.basename(s.path) for s in src) if src else os.path.basename(str(res["excel"]))

    # ---------- 2b) 拆分并送入 EIS 拟合页面
    def run_send_fit(self):
        if self._busy():
            return
        chk = self._check_inputs()
        if not chk:
            return
        in_path, out_dir = chk
        is_chi = self.instrument == "chi"
        o = self.options()
        base_name = result_base(in_path, o)
        header = self._log_header(in_path, out_dir / f"{base_name}_eis_txt.zip", o)

        def job(log, progress, should_stop):
            from ...core import pipeline
            for line in header:
                log(line)
            if is_chi:
                r = pipeline.chi_folder_to_drt_input(in_path, out_dir, o, log)
            else:
                r = pipeline.split_to_drt_input(in_path, out_dir, o, log)
            r.update(excel=in_path, out_dir=out_dir, is_chi=is_chi, sources=o.sources)
            return r

        self._start(job, self._send_fit_done, "拆分并准备拟合输入")

    def send_last_to_fit(self):
        """把上一次拆分的结果送入 EIS 拟合页（不重新读文件）。"""
        if self._busy() or not self.last:
            return
        last = self.last
        o = replace(self.options(), sources=last.get("sources") or [])     # 名字和来源跟着那次拆分走
        is_chi = bool(last.get("is_chi"))

        def job(log, progress, should_stop):
            from ...core import pipeline
            if is_chi:
                r = pipeline.chi_folder_to_drt_input(last["excel"], last["out_dir"], o, log,
                                                     segments=last["segments"])
            else:
                r = pipeline.split_to_drt_input(last["excel"], last["out_dir"], o, log,
                                                segments=last["segments"])
            r.update(excel=last["excel"], out_dir=last["out_dir"], zip_path=last["zip_path"], is_chi=is_chi,
                     sources=o.sources)
            return r

        self._start(job, self._send_fit_done, "准备拟合输入")

    def _send_fit_done(self, res):
        self.pbar.setRange(0, 1); self.pbar.setValue(1)
        self.last = dict(segments=res["segments"], excel=res["excel"], out_dir=res["out_dir"],
                         zip_path=res.get("zip_path"), is_chi=res.get("is_chi", False),
                         sources=res.get("sources") or [])
        self.last_zip = res.get("zip_path")
        g = res["by_group"]
        self.status.emit(f"原位 EIS：已送入拟合，共 {res['count']} 条谱")
        self.notify.emit("已送入 EIS 拟合", f"共 {res['count']} 条谱，可选择电路后开始拟合", True)
        self.banner.show_message(
            f"<b>已送入 EIS 拟合页面</b>：{res['count']} 条谱（initial {g['initial']} / charge {g['charge']} / "
            f"discharge {g['discharge']}），输入文件夹：{res['drt_dir']}", "success")
        name = result_base(res["excel"], replace(self.options(), sources=res.get("sources") or []))
        self.send_to_fit.emit(dict(drt_dir=res["drt_dir"], source=self._source_text(res), name=name,
                                   count=res["count"], by_group=g, skipped=res["skipped"]))

    # ---------- 3) 一键拆分 + DRT
    def run_one_click(self):
        if self._busy():
            if getattr(self, "_stop_btn", None) is self.bt_one:
                self.worker.stop()
                self.bt_one.setEnabled(False)
                self.bt_one.setText("正在停止（当前文件算完后停止）…")
            return
        if self.drt_core is None:
            return Msg.warn(self, "计算模块还在加载，请稍等几秒。")
        chk = self._check_inputs()
        if not chk:
            return
        in_path, out_dir = chk
        is_chi = self.instrument == "chi"
        try:
            params, text = self.drt_params_provider()
        except ValueError as e:
            return Msg.warn(self, f"DRT 参数有误：{e}\n请到 DRT 页面修改。")
        from ...core import pipeline
        o = self.options()
        out_zip = pipeline.default_pipeline_zip(in_path, out_dir, o)
        if os.path.exists(out_zip) and not Msg.ask(self, f"{out_zip}\n已存在，要覆盖吗？", "文件已存在"):
            return
        header = self._log_header(in_path, out_zip, o) + [f"DRT 参数：{text}", "-" * 40]
        core, origin = self.drt_core, self.origin_provider()

        def job(log, progress, should_stop):
            for line in header:
                log(line)
            if is_chi:
                return pipeline.run_chi_folder_and_drt(in_path, out_zip, o, params, log, progress, should_stop,
                                                       drt_core=core, origin=origin)
            return pipeline.run_split_and_drt(in_path, out_zip, o, params, log, progress, should_stop,
                                              drt_core=core, origin=origin)

        self._start(job, self._one_done, "一键拆分 + DRT", stoppable=True)

    def _one_done(self, res):
        self.pbar.setRange(0, 1); self.pbar.setValue(1)
        self.last_zip = res["zip_path"]
        msg = f"分段 {res['count']} 条谱，DRT 成功 {len(res['ok'])} 个"
        if res["failed"]:
            msg += f"，失败 {len(res['failed'])} 个（见压缩包里的 parameters.txt）"
        if res["stopped"]:
            msg = "已中途停止。" + msg
        self.status.emit("原位 EIS：一键拆分 + DRT 完成")
        self.notify.emit("一键拆分 + DRT 完成", msg, True)
        self.banner.show_message(f"<b>一键拆分 + DRT 完成</b>：{msg}。结果已保存到 {res['zip_path']}",
                                 "success", [("打开所在文件夹", lambda: reveal_in_explorer(self.last_zip))])

    # ---------- 工程保存 / 恢复
    def project_state(self, ref):
        in_p = self.ed_in.path()
        if not in_p and not self.parts.parts:
            return None
        kind_in = "dir" if self.instrument == "chi" else "file"
        parts_data = []
        for x in self.parts.parts:
            parts_data.append({
                "file": ref(x["path"], kind=kind_in),
                "direction": x["direction"],
                "initial": x["initial"],
            })
        return {
            "multi": bool(self.sw_multi.isChecked()),
            "input": ref(in_p, kind=kind_in) if in_p else None,
            "parts": parts_data,
            "out_dir": self.ed_out.path(),
            "out_auto": bool(getattr(self, "_out_auto", False)),
            "initial_count": int(self.sp_init.value()),
            "only_three": bool(self.sw_three.isChecked()),
            "enable_freq_filter": bool(self.sw_freq.isChecked()),
            "enable_no_freq_neg_zim": bool(self.sw_neg.isChecked()),
            "freq_threshold": self.ed_th.text().strip(),
            "zim_sign": str(self.cb_sign.currentData() or "auto"),
            "drt_use_freq_min": bool(self.sw_drt_freq.isChecked()),
        }

    def reset_project_state(self):
        self.banner.hide()
        self.last = None
        self.last_zip = None
        self._multi_seed = ""
        self.pbar.setRange(0, 1)
        self.pbar.setValue(0)
        self.ed_in.blockSignals(True)
        self.ed_in.clear()
        self.ed_in.blockSignals(False)
        self.parts.clear_parts()
        self.sw_multi.blockSignals(True)
        self.sw_multi.setChecked(False)
        self.sw_multi.blockSignals(False)
        self._on_multi(False)
        self._load_settings()
        self._sync_enabled()

    def load_project_state(self, state, paths) -> list[str]:
        notes: list[str] = []
        self.reset_project_state()
        if not isinstance(state, dict):
            return notes

        ic = state.get("initial_count", 2)
        if not isinstance(ic, bool) and isinstance(ic, int) and 0 <= ic <= 99:
            self.sp_init.setValue(ic)
        else:
            notes.append("原位 EIS 分段：初始段数无效，已用默认")

        for key, label, sw in (
            ("only_three", "仅导出三列", self.sw_three),
            ("enable_freq_filter", "频率筛选导出", self.sw_freq),
            ("enable_no_freq_neg_zim", "去掉 Freq 且第三列乘 -1", self.sw_neg),
            ("drt_use_freq_min", "DRT 频率下限", self.sw_drt_freq),
        ):
            val = state.get(key)
            if isinstance(val, bool):
                sw.setChecked(val)
            elif val is not None:
                notes.append(f"原位 EIS 分段：{label}设置无效，已用默认")

        th = state.get("freq_threshold", "0.1")
        if isinstance(th, (str, int, float)) and not isinstance(th, bool):
            self.ed_th.setText(str(th))
        else:
            notes.append("原位 EIS 分段：频率阈值无效，已用默认")

        sign = state.get("zim_sign", "auto")
        idx = self.cb_sign.findData(sign)
        if idx >= 0:
            self.cb_sign.setCurrentIndex(idx)
        else:
            self.cb_sign.setCurrentIndex(0)
            notes.append("原位 EIS 分段：虚部符号无效，已用默认")

        fid = state.get("input")
        if fid is not None:
            if isinstance(fid, str) and fid in paths:
                self.ed_in.setText(paths[fid])
            else:
                notes.append(f"原位 EIS 分段：找不到输入数据（{fid}），已跳过")

        valid_dirs = {k for _, k in PART_CHOICES}
        restored_parts = []
        raw_parts = state.get("parts")
        if isinstance(raw_parts, list):
            for idx_p, item in enumerate(raw_parts, start=1):
                if not isinstance(item, dict):
                    continue
                pfid = item.get("file")
                if not (isinstance(pfid, str) and pfid in paths):
                    notes.append(f"原位 EIS 分段：分次测清单第 {idx_p} 份数据找不到，已跳过")
                    continue
                dval = item.get("direction", "auto")
                if dval not in valid_dirs:
                    notes.append(f"原位 EIS 分段：第 {idx_p} 份方向无效，已用默认")
                    dval = "auto"
                ival = item.get("initial")
                if ival is not None and (isinstance(ival, bool) or not isinstance(ival, int) or not (0 <= ival <= 99)):
                    notes.append(f"原位 EIS 分段：第 {idx_p} 份初始段数无效，已用默认")
                    ival = None
                restored_parts.append(dict(path=paths[pfid], direction=dval, initial=ival))

        self._multi_seed = self.ed_in.path()
        self.parts.parts = restored_parts
        multi = state.get("multi", False)
        if not isinstance(multi, bool):
            multi = False
            notes.append("原位 EIS 分段：分次测开关无效，已用默认")
        self.sw_multi.setChecked(multi)
        self.parts.refresh()

        out_dir = state.get("out_dir")
        if isinstance(out_dir, str):
            self.ed_out.setText(out_dir)
        elif out_dir is not None:
            notes.append("原位 EIS 分段：输出文件夹无效，已用默认")
        out_auto = state.get("out_auto")
        if isinstance(out_auto, bool):
            self._out_auto = out_auto
        else:
            self._out_auto = not self.ed_out.text()
        self._sync_enabled()
        return notes
