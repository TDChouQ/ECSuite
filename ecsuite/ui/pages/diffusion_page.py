# -*- coding: utf-8 -*-
"""扩散系数计算页（Randles–Ševčík）。"""
import os

from PyQt5 import QtCore, QtWidgets
from PyQt5.QtCore import Qt

from .. import theme
from ..widgets import Page, Card, PathEdit, Banner, button, muted, Msg

INTRO = ("其中 i_p 为峰电流 (A)，v 为扫速 (V/s)，D 为扩散系数 (cm²/s)，n 为电子转移数，"
         "A 为电极面积 (cm²)，C 为浓度 (mol/cm³)。在一定条件下 i_p 与 √v 成正比，"
         "对 i_p 与 √v 做线性拟合得到斜率，由上式反推出 D。"
         "本页会分别用阳极峰 (Max_Pos) 和阴极峰 (Min_Neg) 进行拟合计算。")


class DiffusionPage(Page):
    def __init__(self, settings):
        super().__init__("扩散系数计算",
                         "基于 Randles–Ševčík 方程，对峰电流 i_p 与 √v 做线性拟合，分别由阳极峰和阴极峰计算扩散系数 D。")
        self.settings = settings
        self.result = None
        self.canvas = None
        self.fig = None

        self.banner = Banner()
        self.body.addWidget(self.banner)

        cols = QtWidgets.QHBoxLayout()
        cols.setSpacing(12)
        left = QtWidgets.QVBoxLayout(); left.setSpacing(12)
        right = QtWidgets.QVBoxLayout(); right.setSpacing(12)
        cols.addLayout(left, 5)
        cols.addLayout(right, 6)
        self.body.addLayout(cols, 1)

        # 原理
        card = Card("原理", "25 ℃")
        f = QtWidgets.QLabel("i_p = 2.69 × 10⁵ · n^(3/2) · A · C · √(D · v)")
        f.setObjectName("Formula")
        f.setTextInteractionFlags(Qt.TextSelectableByMouse)
        card.add(f)
        card.add(muted(INTRO))
        left.addWidget(card)

        # 数据
        card = Card("数据")
        self.ed_extrema = PathEdit("file", (".xlsx",), "CV 分段结果里的 segment_extrema.xlsx（可拖入）")
        row = QtWidgets.QHBoxLayout(); row.setSpacing(10)
        row.addWidget(self.ed_extrema, 1)
        row.addWidget(button("浏览…", on_click=self._pick, min_width=84))
        card.add(QtWidgets.QLabel("segment_extrema.xlsx"))
        card.add(row)
        self.ed_v = QtWidgets.QLineEdit(); self.ed_v.setPlaceholderText("例如：0.1 0.2 0.5")
        self.ed_seg = QtWidgets.QLineEdit(); self.ed_seg.setPlaceholderText("例如：1 2 3")
        card.add(QtWidgets.QLabel("扫速 v 列表 (V/s)，空格分隔"))
        card.add(self.ed_v)
        card.add(QtWidgets.QLabel("对应的 Segment 编号，空格分隔"))
        card.add(self.ed_seg)
        left.addWidget(card)

        # 公式参数
        card = Card("公式参数")
        g = QtWidgets.QGridLayout(); g.setHorizontalSpacing(10); g.setVerticalSpacing(4)
        self.ed_n, self.ed_A, self.ed_C = (QtWidgets.QLineEdit() for _ in range(3))
        for col, (label, ed) in enumerate((("n（电子转移数）", self.ed_n), ("A（电极面积 cm²）", self.ed_A),
                                           ("C（浓度 mol/cm³）", self.ed_C))):
            g.addWidget(muted(label, wrap=False), 0, col)
            g.addWidget(ed, 1, col)
            g.setColumnStretch(col, 1)
        card.add(g)
        left.addWidget(card)

        row = QtWidgets.QHBoxLayout(); row.setSpacing(10)
        self.bt_run = button("线性拟合并计算扩散系数 D", "primary", on_click=self.run)
        self.bt_save = button("保存拟合图像…", on_click=self.save_figure)
        self.bt_save.setEnabled(False)
        row.addWidget(self.bt_run, 1)
        row.addWidget(self.bt_save)
        left.addLayout(row)

        # 结果
        card = Card("计算结果", "可选中复制")
        self.txt = QtWidgets.QPlainTextEdit()
        self.txt.setObjectName("Result")
        self.txt.setReadOnly(True)
        self.txt.setPlainText("尚未计算。")
        self.txt.setMinimumHeight(96)
        card.add(self.txt, 1)
        left.addWidget(card, 1)

        # 拟合图
        self.fig_card = Card("Ip – √v 拟合图")
        self.fig_holder = QtWidgets.QVBoxLayout()
        self.placeholder = muted("完成计算后，拟合图会显示在这里", wrap=False)
        self.placeholder.setAlignment(Qt.AlignCenter)
        self.placeholder.setMinimumHeight(360)
        self.fig_holder.addWidget(self.placeholder, 1)
        self.fig_card.add(self.fig_holder, 1)
        right.addWidget(self.fig_card, 1)

        s = settings
        self.ed_n.setText(s.value("diff/n", "1"))
        self.ed_A.setText(s.value("diff/A", ""))
        self.ed_C.setText(s.value("diff/C", ""))
        self.ed_v.setText(s.value("diff/v", ""))
        self.ed_seg.setText(s.value("diff/seg", ""))

    def set_extrema(self, path, from_cv=True, scan_rate=None):
        self.ed_extrema.setText(path)
        rate_note = ""
        if isinstance(scan_rate, dict):
            v_text = scan_rate.get("v_text", "")
            seg_text = scan_rate.get("seg_text", "")
            if v_text:
                self.ed_v.setText(v_text)
            if seg_text:
                self.ed_seg.setText(seg_text)
            if v_text and seg_text:
                which = "每个扫速用你选的那一圈" if scan_rate.get("picked") else "每个扫速默认取最后一圈"
                rate_note = (
                    f" 已自动填入多扫速列表 <b>{v_text} V/s</b> 与对应 Segment <b>{seg_text}</b>"
                    f"（{which}）。"
                )
        elif scan_rate is not None:
            from ...core.methods.protocol import fmt_num
            rate_str = fmt_num(float(scan_rate))
            self.ed_v.setText(rate_str)
            rate_note = f" 已自动填入扫速 <b>{rate_str} V/s</b>。"
        if from_cv:
            self.banner.show_message(
                f"已填入 CV 分段的结果：<b>{os.path.basename(path)}</b>。{rate_note}"
                f"请确认各 Segment 对应的扫速和公式参数。")

    def _pick(self):
        start = os.path.dirname(self.ed_extrema.path()) or self.settings.value("cv/out_dir", "")
        p, _ = QtWidgets.QFileDialog.getOpenFileName(self, "选择 segment_extrema.xlsx 文件", start,
                                                     "Excel 文件 (*.xlsx)")
        if p:
            self.ed_extrema.setText(os.path.normpath(p))

    def run(self):
        path = self.ed_extrema.path()
        if not path:
            return Msg.warn(self, "请先选择 segment_extrema.xlsx 文件")
        if not os.path.exists(path):
            return Msg.warn(self, f"文件不存在：{path}")
        from ...core import diffusion
        try:
            self.result = diffusion.calc_diffusion(path, self.ed_v.text(), self.ed_seg.text(),
                                                   self.ed_n.text(), self.ed_A.text(), self.ed_C.text())
        except diffusion.InputError as e:
            return Msg.warn(self, str(e))
        except Exception as e:
            return Msg.error(self, f"计算过程中出现未预期错误：\n{e}")
        for k, ed in (("n", self.ed_n), ("A", self.ed_A), ("C", self.ed_C), ("v", self.ed_v), ("seg", self.ed_seg)):
            self.settings.setValue(f"diff/{k}", ed.text())
        self.txt.setPlainText(self.result.text())
        self._draw()
        self.bt_save.setEnabled(True)
        self.banner.hide()
        self.status.emit("扩散系数：计算完成")

    def _draw(self):
        if self.result is None:
            return
        import matplotlib
        from matplotlib.figure import Figure
        from matplotlib.backends.backend_qt5agg import FigureCanvasQTAgg
        from ...core import diffusion
        if self.canvas is None:
            self.fig = Figure(figsize=(6, 4), dpi=100, tight_layout=True)
            self.canvas = FigureCanvasQTAgg(self.fig)
            self.canvas.setMinimumHeight(360)
            self.placeholder.hide()
            self.fig_holder.addWidget(self.canvas, 1)
        with matplotlib.rc_context({"axes.unicode_minus": False}):
            diffusion.draw_fit(self.fig, self.result, theme.plot_colors())
            self.canvas.draw()

    def redraw_figure(self):
        self._draw()

    def theme_changed(self):
        self._draw()

    def save_figure(self):
        if self.result is None:
            return Msg.warn(self, "请先完成拟合，生成图像后再保存。")
        init_dir = os.path.dirname(self.ed_extrema.path()) or os.getcwd()
        p, _ = QtWidgets.QFileDialog.getSaveFileName(
            self, "保存拟合图像", os.path.join(init_dir, "Ip_vs_sqrtv_fit.png"), "PNG 图片 (*.png);;所有文件 (*.*)")
        if not p:
            return
        try:
            from ...core import diffusion
            diffusion.save_fit_figure(self.result, p)
            Msg.info(self, f"图像已保存到：\n{p}")
        except Exception as e:
            Msg.error(self, f"保存图像失败：{e}")

    # ---------- 工程保存 / 恢复
    def project_state(self, ref):
        extrema = self.ed_extrema.path()
        vals = {
            "v": self.ed_v.text().strip(),
            "seg": self.ed_seg.text().strip(),
            "n": self.ed_n.text().strip(),
            "A": self.ed_A.text().strip(),
            "C": self.ed_C.text().strip(),
        }
        if not extrema and not any(vals[k] for k in ("v", "seg", "A", "C")):
            return None
        return {"extrema": ref(extrema, kind="file") if extrema else None, **vals}

    def reset_project_state(self):
        self.result = None
        if self.canvas is not None:
            self.canvas.hide()
        self.placeholder.show()
        self.txt.setPlainText("尚未计算。")
        self.bt_save.setEnabled(False)
        self.banner.hide()
        self.ed_extrema.clear()
        s = self.settings
        self.ed_n.setText(s.value("diff/n", "1"))
        self.ed_A.setText(s.value("diff/A", ""))
        self.ed_C.setText(s.value("diff/C", ""))
        self.ed_v.setText(s.value("diff/v", ""))
        self.ed_seg.setText(s.value("diff/seg", ""))

    def load_project_state(self, state, paths) -> list[str]:
        notes: list[str] = []
        self.reset_project_state()
        if not isinstance(state, dict):
            return notes
        fid = state.get("extrema")
        if fid is not None:
            if isinstance(fid, str) and fid in paths:
                self.ed_extrema.setText(paths[fid])
            else:
                notes.append(f"扩散系数：找不到极值文件（{fid}），已跳过")
        for key, label, ed in (("v", "扫速列表", self.ed_v), ("seg", "Segment 编号", self.ed_seg),
                               ("n", "电子转移数 n", self.ed_n), ("A", "电极面积 A", self.ed_A),
                               ("C", "浓度 C", self.ed_C)):
            if key in state:
                val = state[key]
                if val is None:
                    ed.setText("")
                elif isinstance(val, (str, int, float)) and not isinstance(val, bool):
                    ed.setText(str(val))
                else:
                    notes.append(f"扩散系数：{label}无效，已用默认")
        return notes
