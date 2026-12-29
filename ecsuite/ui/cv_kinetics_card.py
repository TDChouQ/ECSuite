# -*- coding: utf-8 -*-
"""CV 页的“动力学分析”卡片：峰电流扣基线、b 值、电容贡献。用“选圈与热图”里选好的圈，计算在 core/cv_kinetics.py。"""
import dataclasses

from PyQt5 import QtCore, QtWidgets
from PyQt5.QtCore import Qt

from ..core import cv_kinetics, cv_map
from . import theme
from .cv_loops import split_numbers
from .pages.cycler_page import PlotCanvas
from .widgets import Card, button, muted
from .workers import FuncWorker

HINT = "先在上面“选圈与热图”里选好圈（至少 3 个扫速），再点“计算”。"


class KineticsCard(Card):
    log = QtCore.pyqtSignal(str)
    exported = QtCore.pyqtSignal(object)        # export_kinetics 的返回值
    failed = QtCore.pyqtSignal(str)
    to_diffusion = QtCore.pyqtSignal(str, object)

    def __init__(self, loop_card, get_out_dir):
        super().__init__("动力学分析（b 值、电容贡献）", "用上面选好的圈，至少 3 个扫速")
        self.loop_card, self.get_out_dir = loop_card, get_out_dir
        self.result, self.ranges, self.worker = None, {}, None

        self.ed_range = {}
        g = QtWidgets.QGridLayout()
        g.setHorizontalSpacing(10)
        g.setVerticalSpacing(4)
        for col, (kind, name) in enumerate(cv_map.KINDS.items()):
            ed = self.ed_range[kind] = QtWidgets.QLineEdit()
            ed.setPlaceholderText("留空 = 自动；如 3.3 3.8")
            ed.returnPressed.connect(self.calc)
            g.addWidget(muted(f"{name}峰的电位范围（V）", wrap=False), 0, col)
            g.addWidget(ed, 1, col)
            g.setColumnStretch(col, 1)
        self.bt_calc = button("计算", on_click=self.calc, min_width=96)
        g.addWidget(self.bt_calc, 1, 2)
        self.add(g)

        self.lb_result = muted(HINT)
        self.lb_result.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.add(self.lb_result)

        self.plot = PlotCanvas(min_h=560)
        self.plot.setFixedHeight(600)
        self.plot.canvas.wheelEvent = lambda ev: ev.ignore()      # 鼠标停在图上时滚轮仍然滚动页面
        self.add(self.plot)

        row = QtWidgets.QHBoxLayout()
        row.setSpacing(10)
        row.addWidget(muted("虚线是基线，点线是扣基线后的峰高。基线不对时填峰的电位范围再算。"), 1)
        self.bt_diff = button("用扣基线的峰电流算扩散系数 →", on_click=self._to_diffusion)
        self.bt_export = button("导出动力学结果", "primary", on_click=self.export, min_width=130)
        row.addWidget(self.bt_diff)
        row.addWidget(self.bt_export)
        self.add(row)

        loop_card.changed.connect(self.clear)
        self.clear()

    def is_running(self) -> bool:
        return self.worker is not None and self.worker.isRunning()

    def clear(self):
        """选的圈变了：丢掉旧结果，避免导出和当前选择对不上的数。"""
        self.result = None
        self.plot.hide()
        self.lb_result.setText(HINT)
        self._sync()

    def _sync(self, busy=False):
        self.bt_calc.setEnabled(bool(self.loop_card.loops) and not busy)
        for b in (self.bt_diff, self.bt_export):
            b.setEnabled(self.result is not None and not busy)

    def _read_ranges(self) -> dict:
        out = {}
        for kind, ed in self.ed_range.items():
            v = split_numbers(ed.text())
            if not v:
                continue
            if len(v) != 2 or v[0] == v[1]:
                raise cv_map.SelectError(f"{cv_map.KINDS[kind]}峰的电位范围要填两个不同的数，如 3.3 3.8；留空是自动。")
            out[kind] = (min(v), max(v))
        return out

    def calc(self):
        if not self.loop_card.loops or self.is_running():
            return
        self.clear()
        try:
            self.ranges = self._read_ranges()
            self.result = cv_kinetics.analyze(self.loop_card.loops, self.ranges)
        except cv_map.SelectError as e:
            self.lb_result.setText(str(e))
            return self._sync()
        text = cv_kinetics.summary(self.result)
        if self.result.notes:
            text += "\n" + "\n".join(f"注意：{n}" for n in self.result.notes)
        self.lb_result.setText(text)
        self._draw()
        self._sync()

    def _draw(self):
        if self.result is None:
            return

        def draw(fig, style):
            fig.set_layout_engine("constrained")
            cv_kinetics.draw(fig, self.result, colors=theme.plot_colors())
        self.plot.show()
        self.plot.render(draw)

    def theme_changed(self):
        self._draw()

    def _to_diffusion(self):
        out_dir = self.get_out_dir() if self.result is not None else None
        if not out_dir:
            return
        try:
            path = cv_kinetics.save_extrema(self.result, out_dir, self.loop_card.out_name())
        except OSError as e:
            return self.failed.emit(f"扣基线的极值表写不进去：{e}")
        self.log.emit(f"已保存扣基线的峰电流：{path}")
        self.to_diffusion.emit(path, {**cv_map.diffusion_lists(self.loop_card.loops), "picked": True})

    def export(self):
        if self.is_running() or self.result is None:
            return
        out_dir = self.get_out_dir()
        if not out_dir:
            return
        loops = [dataclasses.replace(lp) for lp in self.loop_card.loops]
        name, ranges = self.loop_card.out_name(), dict(self.ranges)
        self._sync(True)
        self.worker = FuncWorker(lambda log, progress, should_stop: cv_kinetics.export_kinetics(loops, out_dir, name, ranges, log=log),
                                 self, quiet_errors=(ValueError,))
        self.worker.log.connect(self.log)
        self.worker.done.connect(self.exported.emit)
        self.worker.error.connect(self.failed.emit)
        self.worker.finished.connect(lambda: self._sync(False))
        self.worker.start()

    # ---------- 工程保存 / 恢复
    def project_state(self) -> dict:
        return {"ranges": {k: ed.text().strip() for k, ed in self.ed_range.items()}}

    def reset_project_state(self):
        for ed in self.ed_range.values():
            ed.clear()
        self.ranges = {}
        self.clear()

    def load_project_state(self, state) -> list[str]:
        notes: list[str] = []
        self.reset_project_state()
        if not isinstance(state, dict):
            return notes
        ranges = state.get("ranges")
        if isinstance(ranges, dict):
            for k, ed in self.ed_range.items():
                val = ranges.get(k, "")
                if isinstance(val, str):
                    ed.setText(val)
                elif val is not None:
                    notes.append(f"CV 动力学：{cv_map.KINDS[k]}峰电位范围无效，已清空")
        return notes
