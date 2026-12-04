# -*- coding: utf-8 -*-
"""原位 EIS 分段页（含与 DRT 的联动）。"""
import os
from pathlib import Path

from PyQt5 import QtCore, QtWidgets

from ..widgets import (Page, Card, PathEdit, path_grid, Switch, Banner, LogView, log_card,
                       button, set_kind, muted, hline, Msg, reveal_in_explorer)
from ..workers import FuncWorker

SIGN_CHOICES = [("自动判断", "auto"), ("保持不变", "keep"), ("取反（数据存的是 −Z″）", "flip")]


class EISPage(Page):
    send_to_drt = QtCore.pyqtSignal(dict)       # 分段结果已写成 DRT 输入文件夹
    goto_drt = QtCore.pyqtSignal()              # “修改参数”

    def __init__(self, settings, drt_params_provider, origin_provider=lambda: False):
        super().__init__("原位 EIS 分段",
                         "读取东华工作站导出的原位 EIS Excel，按 Segment 自动分段，按电位分为 "
                         "initial / charge / discharge。分段结果可以直接送去做 DRT。")
        self.settings = settings
        self.drt_params_provider = drt_params_provider     # () -> (DRTParams, 说明文字)；参数无效时抛 ValueError
        self.origin_provider = origin_provider             # () -> 是否同时输出 Origin 脚本
        self.drt_core = None
        self.worker = None
        self.last = None            # 上一次分段的结果（segments、excel、out_dir、zip_path）
        self.last_zip = None

        self.banner = Banner()
        self.body.addWidget(self.banner)

        # 文件
        card = Card("文件", "可以把文件 / 文件夹直接拖到输入框里")
        self.ed_in = PathEdit("file", (".xlsx", ".xls"), "东华工作站导出的原位 EIS 数据（.xlsx / .xls）")
        self.ed_out = PathEdit("dir", placeholder="结果保存到这个文件夹")
        self.ed_in.textChanged.connect(self._auto_out)
        card.add(path_grid([
            ("输入 Excel 文件", self.ed_in, button("选择文件…", on_click=self._pick_in, min_width=96)),
            ("输出文件夹", self.ed_out, button("选择文件夹…", on_click=self._pick_out, min_width=96)),
        ]))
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
        row.addWidget(muted("前 N 段归入 initial 文件夹", wrap=False), 1)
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
        self.bt_one = button("一键拆分 + DRT", "accent-outline", on_click=self.run_one_click,
                             tip="用 DRT 页面当前的参数，一次完成分段和 DRT，得到一个总压缩包")
        row = QtWidgets.QHBoxLayout(); row.setSpacing(10)
        row.addWidget(self.bt_send, 1)
        row.addWidget(self.bt_one, 1)
        card._lay.addStretch(1)
        card.add(row)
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

        self._load_settings()
        self._sync_enabled()
        self.set_drt_core(None)
        self.refresh_params_summary()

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
        s.setValue("eis/out_dir", self.ed_out.path())
        s.setValue("eis/last_dir", os.path.dirname(self.ed_in.path()))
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

    # ---------- 选择
    def _auto_out(self, _):
        p = self.ed_in.path()
        if getattr(self, "_out_auto", False) and os.path.isfile(p):
            self.ed_out.setText(os.path.dirname(p))

    def _pick_in(self):
        start = os.path.dirname(self.ed_in.path()) or self.settings.value("eis/last_dir", "")
        p, _ = QtWidgets.QFileDialog.getOpenFileName(self, "选择 Excel 文件", start,
                                                     "Excel 文件 (*.xlsx *.xls);;所有文件 (*.*)")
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
            drt_use_freq_min=self.sw_drt_freq.isChecked(), zim_sign=self.cb_sign.currentData())

    def _check_inputs(self):
        in_path, out_dir = self.ed_in.path(), self.ed_out.path()
        if not in_path:
            Msg.warn(self, "请先选择输入Excel文件。"); return None
        if not os.path.isfile(in_path):
            Msg.warn(self, f"文件不存在：{in_path}"); return None
        if not out_dir:
            Msg.warn(self, "请先选择输出文件夹。"); return None
        self._save_settings()
        return Path(in_path), Path(out_dir)

    def _start(self, job, on_done, label, stoppable=False):
        self.banner.hide()
        self.log.clear()
        self.pbar.setRange(0, 0)
        for b in (self.bt_run, self.bt_send, self.bt_one):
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
        set_kind(self.bt_one, "accent-outline")
        self.set_drt_core(self.drt_core)

    def _log_header(self, in_path, target, o):
        return [f"输入文件：{in_path}", f"输出压缩包：{target}", f"仅导出三列：{o.only_three}",
                f"初始段数：{o.initial_count}", f"频率阈值：{o.freq_threshold} Hz",
                f"额外导出 Freq≥阈值：{o.enable_freq_filter}，额外导出去掉Freq且第三列乘-1：{o.enable_no_freq_neg_zim}",
                "-" * 40]

    # ---------- 1) 只拆分（原有功能）
    def run_split(self):
        if self._busy():
            return
        chk = self._check_inputs()
        if not chk:
            return
        in_path, out_dir = chk
        o = self.options()
        zip_path = out_dir / f"{in_path.stem}_eis_txt.zip"
        header = self._log_header(in_path, zip_path, o)

        def job(log, progress, should_stop):
            from ...core import eis_split
            for line in header:
                log(line)
            out_dir.mkdir(parents=True, exist_ok=True)
            segs = eis_split.collect_segments(in_path, o.initial_count, log)
            n = 0
            if segs:
                n = eis_split.write_split_zip(segs, zip_path, log, o.only_three, o.freq_threshold,
                                              o.enable_freq_filter, o.enable_no_freq_neg_zim)
            return dict(n=n, segments=segs, excel=in_path, out_dir=out_dir, zip_path=str(zip_path),
                        counts=eis_split.group_counts(segs))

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
            [("把这次结果送入 DRT →", self.send_last), ("打开所在文件夹", lambda: reveal_in_explorer(self.last_zip))])

    # ---------- 2) 拆分并送入 DRT 页面
    def run_send(self):
        if self._busy():
            return
        chk = self._check_inputs()
        if not chk:
            return
        in_path, out_dir = chk
        o = self.options()
        header = self._log_header(in_path, out_dir / f"{in_path.stem}_eis_txt.zip", o)

        def job(log, progress, should_stop):
            from ...core import pipeline
            for line in header:
                log(line)
            r = pipeline.split_to_drt_input(in_path, out_dir, o, log)
            r.update(excel=in_path, out_dir=out_dir)
            return r

        self._start(job, self._send_done, "拆分并准备 DRT 输入")

    def send_last(self):
        """把上一次拆分的结果送入 DRT（不重新读 Excel）。"""
        if self._busy() or not self.last:
            return
        last, o = self.last, self.options()

        def job(log, progress, should_stop):
            from ...core import pipeline
            r = pipeline.split_to_drt_input(last["excel"], last["out_dir"], o, log, segments=last["segments"])
            r.update(excel=last["excel"], out_dir=last["out_dir"], zip_path=last["zip_path"])
            return r

        self._start(job, self._send_done, "准备 DRT 输入")

    def _send_done(self, res):
        self.pbar.setRange(0, 1); self.pbar.setValue(1)
        self.last = dict(segments=res["segments"], excel=res["excel"], out_dir=res["out_dir"],
                         zip_path=res.get("zip_path"))
        self.last_zip = res.get("zip_path")
        g = res["by_group"]
        self.status.emit(f"原位 EIS：已送入 DRT，共 {res['count']} 条谱")
        self.notify.emit("已送入 DRT", f"共 {res['count']} 条谱，确认参数后点“开始处理”", True)
        self.banner.show_message(
            f"<b>已送入 DRT 页面</b>：{res['count']} 条谱（initial {g['initial']} / charge {g['charge']} / "
            f"discharge {g['discharge']}），DRT 输入文件夹：{res['drt_dir']}", "success")
        self.send_to_drt.emit(dict(drt_dir=res["drt_dir"], source=os.path.basename(str(res["excel"])),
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
        try:
            params, text = self.drt_params_provider()
        except ValueError as e:
            return Msg.warn(self, f"DRT 参数有误：{e}\n请到 DRT 页面修改。")
        from ...core import pipeline
        o = self.options()
        out_zip = pipeline.default_pipeline_zip(in_path, out_dir)
        if os.path.exists(out_zip) and not Msg.ask(self, f"{out_zip}\n已存在，要覆盖吗？", "文件已存在"):
            return
        header = self._log_header(in_path, out_zip, o) + [f"DRT 参数：{text}", "-" * 40]
        core, origin = self.drt_core, self.origin_provider()

        def job(log, progress, should_stop):
            for line in header:
                log(line)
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
