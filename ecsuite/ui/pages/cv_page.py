# -*- coding: utf-8 -*-
"""CV 分段导出页（支持东华 xlsx/xls/txt/csv 与辰华 CHI 单/多文件 txt）。"""
import os
from pathlib import Path

from PyQt5 import QtCore, QtWidgets

from ..cv_kinetics_card import KineticsCard
from ..cv_loops import LoopCard
from ..instrument import instrument_label, normalize_instrument
from ..widgets import (Page, Card, PathEdit, Switch, Banner, LogView, log_card,
                       button, muted, Msg, reveal_in_explorer)
from ..workers import FuncWorker

DONGHUA_EXTS = (".xlsx", ".xls", ".txt", ".csv")
CHI_EXTS = (".txt",)


class CVPage(Page):
    send_to_diffusion = QtCore.pyqtSignal(str, object)        # (segment_extrema.xlsx 路径, scan_rate 或 dict)
    request_switch_instrument = QtCore.pyqtSignal(str)

    def __init__(self, settings, instrument="donghua"):
        super().__init__("CV 分段导出",
                         "读取东华工作站导出的循环伏安（Multiple CV）数据（.xlsx/.xls/.txt/.csv），"
                         "按 Segment 拆分成 txt，并汇总每段的峰电流。")
        self.settings = settings
        self.instrument = normalize_instrument(instrument)
        self.worker = None
        self.last_zip = None
        self.zip_files = []
        self.last_scan_rate = None
        self.last_diffusion_info = None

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
        card.add(muted("导出的 ZIP 包含 datas/、figures/（可选）和 segment_extrema.xlsx；辰华模式可一次选择多个不同扫速的 txt 合并导出"))
        self.body.addWidget(card)

        # 选圈与热图
        self.loop_card = LoopCard(settings, self._checked_files, self._checked_out_dir)
        self.loop_card.log.connect(lambda s: self.log.append(s))
        self.loop_card.exported.connect(self._map_done)
        self.loop_card.failed.connect(lambda msg: self.log.append(f"[错误] {msg}"))
        self.ed_xlsx.textChanged.connect(lambda _: self.loop_card.clear())

        # 动力学分析
        self.kin_card = KineticsCard(self.loop_card, self._checked_out_dir)
        self.kin_card.log.connect(lambda s: self.log.append(s))
        self.kin_card.exported.connect(self._kin_done)
        self.kin_card.failed.connect(lambda msg: self.log.append(f"[错误] {msg}"))
        self.kin_card.to_diffusion.connect(self.send_to_diffusion)

        # 运行
        row = QtWidgets.QHBoxLayout()
        row.setSpacing(12)
        self.pbar = QtWidgets.QProgressBar()
        self.pbar.setRange(0, 1); self.pbar.setValue(0)
        self.bt_run = button("开始处理", "primary", on_click=self.run, min_width=120)
        row.addWidget(self.pbar, 1)
        row.addWidget(self.bt_run)
        self.body.addLayout(row)
        self.body.addWidget(self.loop_card)
        self.body.addWidget(self.kin_card)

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
                "读取辰华（CHI）导出的循环伏安（.txt），支持单文件或一次选择多个不同扫速文件合并，"
                "自动按拐点分圈导出 txt，并汇总每圈峰电流与扫速。"
            )
            self.lb_in.setText("CHI CV 文件")
            self.ed_xlsx.exts = CHI_EXTS
            self.ed_xlsx.setPlaceholderText("辰华 CV 数据（.txt，可多选不同扫速文件，用分号分隔）")
        else:
            self.lb_desc.setText(
                "读取东华工作站导出的循环伏安（Multiple CV）数据（.xlsx / .xls / .txt / .csv），"
                "按 Segment 拆分成 txt，并汇总每段的峰电流。"
            )
            self.lb_in.setText("CV 数据文件")
            self.ed_xlsx.exts = DONGHUA_EXTS
            self.ed_xlsx.setPlaceholderText("东华工作站导出的 CV 数据（.xlsx / .xls / .txt / .csv）")

    # ---------- 选择与多文件解析
    def set_input_files(self, paths):
        """设置一个或多个输入文件路径（多个文件用 '; ' 分隔，供多扫速 CHI CV 合并使用）。"""
        normed = [os.path.normpath(str(p)) for p in paths if str(p).strip()]
        self.ed_xlsx.setText("; ".join(normed))

    def _resolve_input_files(self) -> list[str]:
        raw = self.ed_xlsx.text().strip()
        if not raw:
            return []
        # 若整体本身是一个存在的文件路径，直接作为单文件（兼容路径中偶然含分号）
        single = raw.strip('"')
        if os.path.isfile(single):
            return [single]
        parts = [p.strip().strip('"') for p in raw.split(";") if p.strip()]
        return parts

    def _auto_out(self, text):
        files = self._resolve_input_files()
        if getattr(self, "_out_auto", False) and files and os.path.isfile(files[0]):
            self.ed_out.setText(os.path.dirname(files[0]))

    def _pick_file(self):
        files = self._resolve_input_files()
        start = (os.path.dirname(files[0]) if files else "") or self.settings.value("cv/last_dir", "")
        if self.instrument == "chi":
            filt = "辰华 CV 文件 (*.txt);;所有文件 (*.*)"
            ps, _ = QtWidgets.QFileDialog.getOpenFileNames(self, "选择一个或多个辰华 CV 文件", start, filt)
            if ps:
                self.set_input_files(ps)
        else:
            filt = "东华 CV 文件 (*.xlsx *.xls *.txt *.csv);;所有文件 (*.*)"
            p, _ = QtWidgets.QFileDialog.getOpenFileName(self, "选择 CV 数据文件", start, filt)
            if p:
                self.ed_xlsx.setText(os.path.normpath(p))

    def _pick_out(self):
        d = QtWidgets.QFileDialog.getExistingDirectory(self, "选择输出文件夹", self.ed_out.path())
        if d:
            self._out_auto = False
            self.ed_out.setText(os.path.normpath(d))

    # ---------- 运行
    def _checked_out_dir(self):
        """输出文件夹；没有选时提示并返回空。"""
        out_dir = self.ed_out.path()
        if not out_dir:
            Msg.warn(self, "请先选择输出文件夹")
        return out_dir

    def _checked_files(self, need_out=False):
        """检查输入文件（存在、格式认识、和当前仪器一致），通过时返回文件列表，否则提示并返回 None。"""
        files = self._resolve_input_files()
        if not files:
            Msg.warn(self, "请先选择 CV 数据文件")
            return None
        missing = [f for f in files if not os.path.isfile(f)]
        if missing:
            Msg.warn(self, f"文件不存在：{missing[0]}")
            return None
        if need_out and not self._checked_out_dir():
            return None

        from ...core import readers
        fmts = []
        for f in files:
            try:
                fmt = readers.detect_format(f)
            except Exception as e:
                Msg.error(self, f"读取文件失败（{Path(f).name}）：{e}")
                return None
            if fmt == "unknown":
                Msg.error(
                    self,
                    f"无法识别文件格式：{Path(f).name}\n请确认该文件是东华或辰华工作站导出的 CV 数据。",
                )
                return None
            fmts.append(fmt)

        if len(files) > 1:
            if any(fmt != "chi" for fmt in fmts):
                Msg.error(self, "多文件合并仅支持辰华（CHI）CV 文本文件，请检查所选文件。")
                return None
            if self.instrument != "chi":
                if not Msg.ask_switch(self, "所选文件像是辰华数据，要切换到辰华吗？"):
                    return None
                self.request_switch_instrument.emit("chi")
        else:
            fmt = fmts[0]
            if fmt != self.instrument:
                target_label = instrument_label(fmt)
                if not Msg.ask_switch(self, f"这像是{target_label}数据，要切换到{target_label}吗？"):
                    return None
                self.request_switch_instrument.emit(fmt)
        return files

    def run(self):
        if self.worker and self.worker.isRunning():
            return
        files = self._checked_files(need_out=True)
        if not files:
            return
        out_dir = self.ed_out.path()
        figs = self.sw_figs.isChecked()
        self.settings.setValue("cv/out_dir", out_dir)
        self.settings.setValue("cv/last_dir", os.path.dirname(files[0]))
        self.settings.setValue("cv/figs", figs)

        self.banner.hide()
        self.pbar.setRange(0, 0)
        self.bt_run.setEnabled(False)
        self.bt_run.setText("处理中…")
        self.log.append("开始处理...")
        self.status.emit("CV 分段：处理中…")

        def job(log, progress, should_stop):
            from ...core import cv
            if len(files) > 1:
                return cv.export_chi_cv_multi_zip(files, out_dir, figs, log, progress)
            return cv.export_cv_zip(files[0], out_dir, figs, log, progress)

        self.worker = FuncWorker(job, self, quiet_errors=(ValueError,))
        self.worker.log.connect(self.log.append)
        self.worker.progress.connect(lambda d, t: (self.pbar.setRange(0, max(t, 1)), self.pbar.setValue(d)))
        self._run_files = files
        self.worker.done.connect(self._done)
        self.worker.error.connect(self._error)
        self.worker.finished.connect(self._finished)
        self.worker.start()

    def _done(self, res):
        self.last_zip = res["zip_path"]
        self.zip_files = self._run_files
        self.last_scan_rate = res.get("scan_rate")
        if res.get("diffusion_v") and res.get("diffusion_seg"):
            self.last_diffusion_info = {
                "v_text": res["diffusion_v"],
                "seg_text": res["diffusion_seg"],
            }
        else:
            self.last_diffusion_info = self.last_scan_rate

        self.pbar.setRange(0, 1); self.pbar.setValue(1)
        self.status.emit(f"CV 分段：完成，共 {res['segments']} 个 Segment")
        self.notify.emit("CV 分段完成", f"共 {res['segments']} 个 Segment，已保存 {os.path.basename(res['zip_path'])}", True)
        if res.get("file_groups"):
            extra = f"（已合并 {len(res['file_groups'])} 个扫速文件）"
        elif self.last_scan_rate is not None:
            extra = f"（扫速 {self.last_scan_rate:g} V/s）"
        else:
            extra = ""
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
        # 在“选圈与热图”里选好了圈时，用选中的那几圈
        info = self.loop_card.diffusion_info(self.zip_files) or self.last_diffusion_info
        self.send_to_diffusion.emit(p, info)

    def _map_done(self, res):
        path = res["zip_path"]
        self.status.emit("CV 热图：导出完成")
        self.notify.emit("CV 热图导出完成", f"已保存 {os.path.basename(path)}", True)
        self.banner.show_message(f"<b>热图已导出</b>：{len(res['rates'])} 个扫速，已保存到 {path}", "success",
                                 [("打开所在文件夹", lambda: reveal_in_explorer(path))])

    def _kin_done(self, res):
        path = res["zip_path"]
        self.status.emit("CV 动力学：导出完成")
        self.notify.emit("CV 动力学导出完成", f"已保存 {os.path.basename(path)}", True)
        self.banner.show_message(f"<b>动力学结果已导出</b>：{len(res['result'].rates)} 个扫速，已保存到 {path}", "success",
                                 [("打开所在文件夹", lambda: reveal_in_explorer(path))])

    def theme_changed(self):
        self.loop_card.theme_changed()
        self.kin_card.theme_changed()

    # ---------- 工程保存 / 恢复
    def project_state(self, ref):
        files = self._resolve_input_files()
        if not files:
            return None
        return {
            "files": [ref(p, kind="file") for p in files],
            "out_dir": self.ed_out.path(),
            "out_auto": bool(getattr(self, "_out_auto", False)),
            "figs": bool(self.sw_figs.isChecked()),
            "loop": self.loop_card.project_state(),
            "kinetics": self.kin_card.project_state(),
        }

    def reset_project_state(self):
        self.banner.hide()
        self.ed_xlsx.clear()
        self.ed_out.setText(self.settings.value("cv/out_dir", ""))
        self._out_auto = not self.ed_out.text()
        self.sw_figs.setChecked(self.settings.value("cv/figs", True, type=bool))
        self.last_zip = None
        self.zip_files = []
        self.last_scan_rate = None
        self.last_diffusion_info = None
        self.pbar.setRange(0, 1)
        self.pbar.setValue(0)
        self.loop_card.reset_project_state()
        self.kin_card.reset_project_state()

    def load_project_state(self, state, paths) -> list[str]:
        notes: list[str] = []
        self.reset_project_state()
        if not isinstance(state, dict):
            return notes

        raw_files = state.get("files")
        found: list[str] = []
        if isinstance(raw_files, list):
            for fid in raw_files:
                if isinstance(fid, str) and fid in paths:
                    found.append(paths[fid])
                else:
                    notes.append(f"CV 分段：找不到输入文件（{fid}），已跳过")
        if found:
            self.set_input_files(found)

        out_dir = state.get("out_dir")
        if isinstance(out_dir, str):
            self.ed_out.setText(out_dir)
        elif out_dir is not None:
            notes.append("CV 分段：输出目录无效，已用默认")
        out_auto = state.get("out_auto")
        if isinstance(out_auto, bool):
            self._out_auto = out_auto
        else:
            self._out_auto = not self.ed_out.text()

        figs = state.get("figs", True)
        if isinstance(figs, bool):
            self.sw_figs.setChecked(figs)
        else:
            notes.append("CV 分段：是否出图设置无效，已用默认")

        notes.extend(self.loop_card.load_project_state(state.get("loop"), found))
        notes.extend(self.kin_card.load_project_state(state.get("kinetics")))
        return notes
