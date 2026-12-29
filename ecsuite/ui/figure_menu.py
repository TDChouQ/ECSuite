# -*- coding: utf-8 -*-
"""
图的右键菜单：复制成论文尺寸的图片，或存成 PNG / PDF / SVG / TIFF。

画布自己不处理右键，事件会一直传到主窗口，主窗口再调用 popup()，所以对所有 matplotlib 画布都有效，
各页面不用单独接。
深色模式下也按浅色出图：先临时切到浅色重画一次，复制完再切回来。画布或它的上级控件要有 redraw_figure()。
"""
from __future__ import annotations

import os

from PyQt5 import QtCore, QtGui, QtWidgets

from ..core import figio
from . import theme
from .widgets import Msg

FILTERS = {"png": "PNG 图片，600 dpi (*.png)", "pdf": "PDF 矢量图，文字可编辑 (*.pdf)", "svg": "SVG 矢量图 (*.svg)",
           "tif": "TIFF 图片，600 dpi (*.tif)"}
PNG_MIME = 'application/x-qt-windows-mime;windows_type="PNG"'      # Word / PPT 优先读这一格式，带 dpi，贴进去就是实际尺寸


def _redrawer(canvas):
    w = canvas
    while w is not None:
        fn = getattr(w, "redraw_figure", None)
        if callable(fn):
            return fn
        w = w.parentWidget()
    return None


class _LightFigure:
    """with _LightFigure(canvas) as fig：深色模式时 fig 是用浅色重画过的。"""

    def __init__(self, canvas):
        self.canvas, self.old, self.redraw = canvas, theme.current()["name"], _redrawer(canvas)

    def __enter__(self):
        if self.old != "light" and self.redraw:
            theme.set_current("light")
            self.redraw()
        return self.canvas.figure

    def __exit__(self, *_):
        if self.old != "light" and self.redraw:
            theme.set_current(self.old)
            self.redraw()
        return False


def copy_figure(canvas, width: str) -> None:
    with _LightFigure(canvas) as fig:
        data = figio.paper_png(fig, width)
    mime = QtCore.QMimeData()
    mime.setImageData(QtGui.QImage.fromData(data, "PNG"))
    mime.setData(PNG_MIME, data)
    QtWidgets.QApplication.clipboard().setMimeData(mime)


def save_figure(canvas, path: str, width: str) -> str:
    with _LightFigure(canvas) as fig:
        return figio.save_paper(fig, path, width)


class FigureMenu(QtCore.QObject):
    """settings 只用来记住上次保存图的文件夹；say(文字) 在状态栏显示结果。"""

    def __init__(self, settings, say=lambda _t: None, parent=None):
        super().__init__(parent)
        self.settings, self.say = settings, say

    def popup(self, global_pos) -> bool:
        """鼠标下面是图就弹出菜单，返回 True。"""
        w = QtWidgets.QApplication.widgetAt(global_pos)
        if not (hasattr(w, "figure") and hasattr(w, "mpl_connect")):
            return False
        self.build(w).exec_(global_pos)
        return True

    def build(self, canvas):
        m = QtWidgets.QMenu(canvas)
        m.setAttribute(QtCore.Qt.WA_DeleteOnClose)
        suggest = figio.default_width(canvas.figure)
        for head, fn in (("复制图片", self.copy), ("保存图片", self.save)):
            for key, label in figio.WIDTH_LABELS.items():
                a = m.addAction(f"{head}（{label}）" + ("…" if fn == self.save else ""))
                a.triggered.connect(lambda _=False, f=fn, k=key: f(canvas, k))
                if key == suggest:
                    font = a.font(); font.setBold(True); a.setFont(font)
            m.addSeparator()
        return m

    def copy(self, canvas, width):
        try:
            copy_figure(canvas, width)
        except Exception as e:
            return Msg.error(canvas, f"复制图片失败：{e}")
        self.say(f"已复制图片（{figio.WIDTH_LABELS[width]}，600 dpi），可以直接粘贴到 Word 或 PPT")

    def save(self, canvas, width, path=None):
        if path is None:
            start = os.path.join(str(self.settings.value("figure/dir", "") or os.path.expanduser("~")), "图.pdf")
            path, chosen = QtWidgets.QFileDialog.getSaveFileName(
                canvas, "保存论文图", start, ";;".join(FILTERS[k] for k in ("pdf", "svg", "png", "tif")))
            if not path:
                return None
            if not path.lower().endswith((".png", ".pdf", ".svg", ".tif", ".tiff")):
                path += next((f".{k}" for k, f in FILTERS.items() if f == chosen), ".pdf")
        try:
            save_figure(canvas, path, width)
        except Exception as e:
            return Msg.error(canvas, f"保存图片失败：{e}")
        self.settings.setValue("figure/dir", os.path.dirname(path))
        self.say(f"图片已保存：{path}")
        return path
