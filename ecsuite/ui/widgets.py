# -*- coding: utf-8 -*-
"""可复用控件：卡片、路径输入（支持拖放）、开关、提示条、日志框、导航按钮、消息框。"""
import os
import sys

from PyQt5 import QtCore, QtGui, QtWidgets
from PyQt5.QtCore import Qt

from . import theme


# ---------------------------------------------------------------- 消息框（测试时可静默）
class Msg:
    silent = False            # True 时不弹窗，只记录（界面自动测试用）
    history = []
    ask_answer = True

    @classmethod
    def _show(cls, kind, parent, title, text):
        cls.history.append((kind, title, text))
        if cls.silent:
            return cls.ask_answer
        box = QtWidgets.QMessageBox(parent)
        box.setWindowTitle(title)
        box.setText(text)
        box.setTextInteractionFlags(Qt.TextSelectableByMouse)
        if kind == "ask":
            box.setIcon(QtWidgets.QMessageBox.Question)
            yes = box.addButton("确定", QtWidgets.QMessageBox.YesRole)
            box.addButton("取消", QtWidgets.QMessageBox.NoRole)
            yes.setProperty("kind", "primary")
            box.exec_()
            return box.clickedButton() is yes
        box.setIcon({"info": QtWidgets.QMessageBox.Information, "warn": QtWidgets.QMessageBox.Warning,
                     "error": QtWidgets.QMessageBox.Critical}[kind])
        box.addButton("知道了", QtWidgets.QMessageBox.AcceptRole).setProperty("kind", "primary")
        box.exec_()
        return True

    @classmethod
    def info(cls, parent, text, title="完成"): return cls._show("info", parent, title, text)

    @classmethod
    def warn(cls, parent, text, title="提示"): return cls._show("warn", parent, title, text)

    @classmethod
    def error(cls, parent, text, title="出错了"): return cls._show("error", parent, title, text)

    @classmethod
    def ask(cls, parent, text, title="请确认"): return cls._show("ask", parent, title, text)

    @classmethod
    def ask_switch(cls, parent, text, yes_text="切换并继续", no_text="取消", title="格式不匹配"):
        cls.history.append(("ask", title, text))
        if cls.silent:
            return cls.ask_answer
        box = QtWidgets.QMessageBox(parent)
        box.setWindowTitle(title)
        box.setText(text)
        box.setTextInteractionFlags(Qt.TextSelectableByMouse)
        box.setIcon(QtWidgets.QMessageBox.Question)
        yes = box.addButton(yes_text, QtWidgets.QMessageBox.YesRole)
        box.addButton(no_text, QtWidgets.QMessageBox.NoRole)
        yes.setProperty("kind", "primary")
        box.exec_()
        return box.clickedButton() is yes


# ---------------------------------------------------------------- 小工具
def button(text, kind=None, tip=None, on_click=None, min_width=None):
    b = QtWidgets.QPushButton(text)
    if kind:
        b.setProperty("kind", kind)
    if tip:
        b.setToolTip(tip)
    if on_click:
        b.clicked.connect(on_click)
    if min_width:
        b.setMinimumWidth(min_width)
    b.setCursor(Qt.PointingHandCursor)
    return b


def set_kind(btn, kind):
    """切换按钮样式（如 开始 ↔ 停止），需要重新套用 QSS。"""
    btn.setProperty("kind", kind)
    btn.style().unpolish(btn)
    btn.style().polish(btn)


def muted(text, wrap=True):
    lb = QtWidgets.QLabel(text)
    lb.setProperty("muted", "true")
    lb.setWordWrap(wrap)
    return lb


def hline():
    f = QtWidgets.QFrame()
    f.setObjectName("Line")
    f.setFixedHeight(1)
    return f


def reveal_in_explorer(path):
    """在资源管理器里打开并选中文件（非 Windows 时打开所在文件夹）。"""
    path = os.path.normpath(path)
    if sys.platform.startswith("win"):
        if os.path.isdir(path):
            QtCore.QProcess.startDetached("explorer", [path])
        else:
            QtCore.QProcess.startDetached("explorer", ["/select,", path])
    else:
        folder = path if os.path.isdir(path) else os.path.dirname(path)
        QtGui.QDesktopServices.openUrl(QtCore.QUrl.fromLocalFile(folder))


# ---------------------------------------------------------------- 卡片
class Card(QtWidgets.QFrame):
    def __init__(self, title=None, hint=None, parent=None):
        super().__init__(parent)
        self.setObjectName("Card")
        self._lay = QtWidgets.QVBoxLayout(self)
        self._lay.setContentsMargins(16, 14, 16, 16)
        self._lay.setSpacing(10)
        if title:
            head = QtWidgets.QHBoxLayout()
            head.setSpacing(10)
            t = QtWidgets.QLabel(title)
            t.setObjectName("CardTitle")
            head.addWidget(t)
            if hint:
                h = QtWidgets.QLabel(hint)
                h.setObjectName("CardHint")
                head.addWidget(h, 1, Qt.AlignVCenter)
            else:
                head.addStretch(1)
            self.head = head
            self._lay.addLayout(head)

    def add(self, item, stretch=0):
        if isinstance(item, QtWidgets.QLayout):
            self._lay.addLayout(item, stretch)
        else:
            self._lay.addWidget(item, stretch)
        return item


# ---------------------------------------------------------------- 路径输入
class PathEdit(QtWidgets.QLineEdit):
    """可以把文件 / 文件夹直接拖进来的路径输入框。mode: 'file' 或 'dir'。"""

    def __init__(self, mode="file", exts=(), placeholder=""):
        super().__init__()
        self.mode, self.exts = mode, tuple(e.lower() for e in exts)
        self.setPlaceholderText(placeholder)
        self.setAcceptDrops(True)
        self.setClearButtonEnabled(True)

    def path(self):
        return self.text().strip().strip('"')

    def _pick(self, mime):
        for url in mime.urls():
            p = url.toLocalFile()
            if not p:
                continue
            if self.mode == "dir":
                if os.path.isfile(p):
                    p = os.path.dirname(p)
                if os.path.isdir(p):
                    return p
            elif os.path.isfile(p) and (not self.exts or p.lower().endswith(self.exts)):
                return p
        return None

    def dragEnterEvent(self, e):
        if e.mimeData().hasUrls() and self._pick(e.mimeData()):
            e.acceptProposedAction()
        else:
            super().dragEnterEvent(e)

    def dragMoveEvent(self, e):
        if e.mimeData().hasUrls():
            e.acceptProposedAction()
        else:
            super().dragMoveEvent(e)

    def dropEvent(self, e):
        p = self._pick(e.mimeData()) if e.mimeData().hasUrls() else None
        if p:
            self.setText(os.path.normpath(p))
            e.acceptProposedAction()
        else:
            super().dropEvent(e)


def path_grid(rows):
    """rows: [(标签, PathEdit, 按钮)]，返回排好的 QGridLayout。"""
    g = QtWidgets.QGridLayout()
    g.setHorizontalSpacing(10)
    g.setVerticalSpacing(8)
    for r, (label, edit, btn) in enumerate(rows):
        g.addWidget(QtWidgets.QLabel(label), r, 0)
        g.addWidget(edit, r, 1)
        if btn is not None:
            g.addWidget(btn, r, 2)
    g.setColumnStretch(1, 1)
    return g


# ---------------------------------------------------------------- 开关
class Switch(QtWidgets.QAbstractButton):
    """带文字的滑动开关，用法和 QCheckBox 一样（isChecked / setChecked / toggled）。"""
    W, H = 34, 18

    def __init__(self, text="", checked=False):
        super().__init__()
        self.setCheckable(True)
        self.setChecked(checked)
        self.setText(text)
        self.setCursor(Qt.PointingHandCursor)
        self.setSizePolicy(QtWidgets.QSizePolicy.Preferred, QtWidgets.QSizePolicy.Fixed)

    def sizeHint(self):
        fm = self.fontMetrics()
        return QtCore.QSize(self.W + 10 + fm.horizontalAdvance(self.text()) + 4, max(self.H + 6, fm.height() + 6))

    def minimumSizeHint(self):
        return self.sizeHint()

    def hitButton(self, pos):
        return self.rect().contains(pos)

    def paintEvent(self, _):
        c = theme.current()
        p = QtGui.QPainter(self)
        p.setRenderHint(QtGui.QPainter.Antialiasing)
        y = (self.height() - self.H) / 2
        on, enabled = self.isChecked(), self.isEnabled()
        track = QtGui.QColor(c["accent"] if on else c["border_strong"])
        if not enabled:
            track = QtGui.QColor(c["border"])
        p.setPen(Qt.NoPen)
        p.setBrush(track)
        p.drawRoundedRect(QtCore.QRectF(0, y, self.W, self.H), self.H / 2, self.H / 2)
        d = self.H - 4
        x = self.W - d - 2 if on else 2
        p.setBrush(QtGui.QColor("#FFFFFF" if enabled else c["input_disabled"]))
        p.drawEllipse(QtCore.QRectF(x, y + 2, d, d))
        p.setPen(QtGui.QColor(c["text"] if enabled else c["faint"]))
        p.drawText(QtCore.QRectF(self.W + 10, 0, self.width() - self.W - 10, self.height()),
                   Qt.AlignVCenter | Qt.AlignLeft, self.text())


# ---------------------------------------------------------------- 提示条
class Banner(QtWidgets.QFrame):
    closed = QtCore.pyqtSignal()

    def __init__(self, closable=True):
        super().__init__()
        self.setObjectName("Banner")
        lay = QtWidgets.QHBoxLayout(self)
        lay.setContentsMargins(14, 9, 8, 9)
        lay.setSpacing(8)
        self.label = QtWidgets.QLabel()
        self.label.setWordWrap(True)
        self.label.setTextFormat(Qt.RichText)
        self.label.setTextInteractionFlags(Qt.TextSelectableByMouse)
        lay.addWidget(self.label, 1)
        self.actions = QtWidgets.QHBoxLayout()
        self.actions.setSpacing(4)
        lay.addLayout(self.actions)
        if closable:
            x = button("✕", "ghost", "关闭提示", self._close)
            x.setFixedWidth(30)
            lay.addWidget(x)
        self.hide()

    def _close(self):
        self.hide()
        self.closed.emit()

    def clear_actions(self):
        while self.actions.count():
            w = self.actions.takeAt(0).widget()
            if w:
                w.deleteLater()

    def show_message(self, html, kind="info", actions=()):
        self.label.setText(html)
        self.setProperty("kind", kind)
        self.style().unpolish(self)
        self.style().polish(self)
        self.clear_actions()
        for text, fn in actions:
            self.actions.addWidget(button(text, "link", on_click=fn))
        self.show()


# ---------------------------------------------------------------- 日志
class LogView(QtWidgets.QPlainTextEdit):
    def __init__(self, min_height=150):
        super().__init__()
        self.setObjectName("Log")
        self.setReadOnly(True)
        self.setMinimumHeight(min_height)
        self.setMaximumBlockCount(20000)
        self.setLineWrapMode(QtWidgets.QPlainTextEdit.WidgetWidth)

    def append(self, text):
        self.appendPlainText(str(text))
        sb = self.verticalScrollBar()
        sb.setValue(sb.maximum())


def log_card(log_view, title="日志"):
    card = Card(title)
    card.head.addWidget(button("清空", "ghost", on_click=log_view.clear))
    card.add(log_view, 1)
    return card


# ---------------------------------------------------------------- 导航按钮（自绘图标 + 文字）
def _icon_path(kind, r):
    """在 r(QRectF) 内画一个线条图标，返回 QPainterPath。"""
    x, y, w, h = r.x(), r.y(), r.width(), r.height()
    P = lambda fx, fy: QtCore.QPointF(x + fx * w, y + fy * h)
    path = QtGui.QPainterPath()
    if kind == "cv":                 # 循环伏安曲线
        path.moveTo(P(0.05, 0.70))
        path.cubicTo(P(0.35, 0.72), P(0.55, 0.60), P(0.68, 0.12))
        path.cubicTo(P(0.76, 0.30), P(0.86, 0.34), P(0.96, 0.30))
        path.cubicTo(P(0.70, 0.42), P(0.50, 0.50), P(0.36, 0.92))
        path.cubicTo(P(0.28, 0.76), P(0.16, 0.72), P(0.05, 0.70))
    elif kind == "diffusion":        # 散点 + 拟合直线
        path.moveTo(P(0.06, 0.90)); path.lineTo(P(0.94, 0.14))
        for fx, fy in ((0.22, 0.66), (0.48, 0.60), (0.74, 0.22)):
            path.addEllipse(P(fx, fy), 0.085 * w, 0.085 * w)
    elif kind == "eis":              # Nyquist 半圆 + 低频斜线
        path.moveTo(P(0.04, 0.80))
        path.cubicTo(P(0.06, 0.18), P(0.60, 0.18), P(0.62, 0.80))
        path.lineTo(P(0.96, 0.24))
    elif kind == "drt":              # 弛豫时间分布的两个峰
        path.moveTo(P(0.02, 0.86))
        path.cubicTo(P(0.20, 0.86), P(0.22, 0.30), P(0.32, 0.30))
        path.cubicTo(P(0.42, 0.30), P(0.42, 0.78), P(0.52, 0.78))
        path.cubicTo(P(0.60, 0.78), P(0.60, 0.10), P(0.70, 0.10))
        path.cubicTo(P(0.82, 0.10), P(0.80, 0.86), P(0.98, 0.86))
    elif kind == "fit":              # Nyquist 拟合曲线 + 实测散点
        path.moveTo(P(0.06, 0.82))
        path.cubicTo(P(0.08, 0.16), P(0.62, 0.16), P(0.64, 0.82))
        path.lineTo(P(0.95, 0.30))
        for fx, fy in ((0.20, 0.42), (0.48, 0.34), (0.82, 0.54)):
            path.addEllipse(P(fx, fy), 0.075 * w, 0.075 * w)
    elif kind == "arrhenius":        # 坐标轴 + 向下的直线和数据点
        path.moveTo(P(0.08, 0.06)); path.lineTo(P(0.08, 0.92)); path.lineTo(P(0.96, 0.92))
        path.moveTo(P(0.20, 0.18)); path.lineTo(P(0.88, 0.76))
        for fx, fy in ((0.32, 0.28), (0.54, 0.47), (0.76, 0.66)):
            path.addEllipse(P(fx, fy), 0.075 * w, 0.075 * w)
    elif kind == "method":           # 实验步骤列表（方法生成）
        path.addRoundedRect(QtCore.QRectF(x + 0.14 * w, y + 0.08 * h, 0.72 * w, 0.84 * h), 0.10 * w, 0.10 * h)
        for fy in (0.32, 0.52, 0.72):
            path.moveTo(P(0.28, fy)); path.lineTo(P(0.72, fy))
    elif kind == "cycler":           # 充放电曲线（电压平台）
        path.moveTo(P(0.04, 0.16))
        path.cubicTo(P(0.14, 0.62), P(0.30, 0.66), P(0.52, 0.70))
        path.cubicTo(P(0.70, 0.73), P(0.82, 0.78), P(0.96, 0.90))
        path.moveTo(P(0.04, 0.92))
        path.cubicTo(P(0.20, 0.50), P(0.36, 0.46), P(0.56, 0.44))
        path.cubicTo(P(0.74, 0.42), P(0.86, 0.34), P(0.96, 0.08))
    elif kind == "cycling":          # 容量随圈数缓慢衰减的散点
        for k, fx in enumerate((0.10, 0.30, 0.50, 0.70, 0.90)):
            path.addEllipse(P(fx, 0.26 + 0.04 * k + (0.06 if k == 4 else 0)), 0.06 * w, 0.06 * w)
        path.moveTo(P(0.04, 0.92)); path.lineTo(P(0.96, 0.92))
    elif kind == "rate":             # 倍率台阶：容量一段段下降，最后回升
        path.moveTo(P(0.04, 0.22)); path.lineTo(P(0.26, 0.22)); path.lineTo(P(0.26, 0.40))
        path.lineTo(P(0.48, 0.40)); path.lineTo(P(0.48, 0.60)); path.lineTo(P(0.70, 0.60))
        path.lineTo(P(0.70, 0.80)); path.lineTo(P(0.82, 0.80)); path.lineTo(P(0.82, 0.26))
        path.lineTo(P(0.96, 0.26))
    elif kind == "dqdv":             # dQ/dV：上下两个对应的峰
        path.moveTo(P(0.02, 0.40))
        path.cubicTo(P(0.30, 0.40), P(0.36, 0.06), P(0.44, 0.06))
        path.cubicTo(P(0.52, 0.06), P(0.56, 0.40), P(0.98, 0.40))
        path.moveTo(P(0.02, 0.62))
        path.cubicTo(P(0.38, 0.62), P(0.44, 0.94), P(0.52, 0.94))
        path.cubicTo(P(0.60, 0.94), P(0.66, 0.62), P(0.98, 0.62))
    elif kind == "peaks":            # 热图：网格
        path.addRoundedRect(QtCore.QRectF(x + 0.08 * w, y + 0.08 * h, 0.84 * w, 0.84 * h), 0.08 * w, 0.08 * h)
        for f in (0.36, 0.64):
            path.moveTo(P(f, 0.08)); path.lineTo(P(f, 0.92))
            path.moveTo(P(0.08, f)); path.lineTo(P(0.92, f))
    elif kind == "gitt":             # GITT：脉冲 + 弛豫
        path.moveTo(P(0.02, 0.24))
        for x0 in (0.02, 0.34, 0.66):
            path.lineTo(P(x0 + 0.06, 0.24)); path.lineTo(P(x0 + 0.08, 0.70)); path.lineTo(P(x0 + 0.14, 0.76))
            path.cubicTo(P(x0 + 0.18, 0.40), P(x0 + 0.24, 0.34), P(x0 + 0.32, 0.34))
    elif kind == "table":            # 表格
        path.addRoundedRect(QtCore.QRectF(x + 0.06 * w, y + 0.14 * h, 0.88 * w, 0.72 * h), 0.08 * w, 0.08 * h)
        path.moveTo(P(0.06, 0.38)); path.lineTo(P(0.94, 0.38))
        path.moveTo(P(0.06, 0.62)); path.lineTo(P(0.94, 0.62))
        path.moveTo(P(0.40, 0.14)); path.lineTo(P(0.40, 0.86))
    elif kind == "log":              # 日志：几行文字
        for fy, fx in ((0.22, 0.90), (0.42, 0.72), (0.62, 0.90), (0.82, 0.56)):
            path.moveTo(P(0.10, fy)); path.lineTo(P(fx, fy))
    elif kind == "sun":
        path.addEllipse(P(0.5, 0.5), 0.2 * w, 0.2 * w)
        import math
        for k in range(8):
            a = k * math.pi / 4
            path.moveTo(P(0.5 + 0.34 * math.cos(a), 0.5 + 0.34 * math.sin(a)))
            path.lineTo(P(0.5 + 0.47 * math.cos(a), 0.5 + 0.47 * math.sin(a)))
    elif kind == "moon":
        path.moveTo(P(0.80, 0.62))
        path.cubicTo(P(0.40, 0.72), P(0.20, 0.36), P(0.44, 0.12))
        path.cubicTo(P(0.08, 0.20), P(0.06, 0.74), P(0.44, 0.88))
        path.cubicTo(P(0.60, 0.92), P(0.74, 0.80), P(0.80, 0.62))
    elif kind == "project":          # 文件夹图标（工程文件）
        path.moveTo(P(0.08, 0.24))
        path.lineTo(P(0.38, 0.24))
        path.lineTo(P(0.48, 0.34))
        path.lineTo(P(0.92, 0.34))
        path.lineTo(P(0.92, 0.84))
        path.lineTo(P(0.08, 0.84))
        path.closeSubpath()
    return path


class NavButton(QtWidgets.QAbstractButton):
    def __init__(self, text, icon, checkable=True):
        super().__init__()
        self.icon_kind = icon
        self.setText(text)
        self.setCheckable(checkable)
        self.setCursor(Qt.PointingHandCursor)
        self.setFixedHeight(34)
        self.setSizePolicy(QtWidgets.QSizePolicy.Expanding, QtWidgets.QSizePolicy.Fixed)
        self._hover = False

    def set_icon(self, kind):
        self.icon_kind = kind
        self.update()

    def enterEvent(self, e):
        self._hover = True; self.update()

    def leaveEvent(self, e):
        self._hover = False; self.update()

    def paintEvent(self, _):
        c = theme.current()
        p = QtGui.QPainter(self)
        p.setRenderHint(QtGui.QPainter.Antialiasing)
        r = QtCore.QRectF(self.rect()).adjusted(0, 1, 0, -1)
        on = self.isChecked()
        if on or self._hover:
            p.setPen(Qt.NoPen)
            p.setBrush(QtGui.QColor(c["accent_soft"] if on else c["hover"]))
            p.drawRoundedRect(r, 8, 8)
        if on:
            p.setBrush(QtGui.QColor(c["accent"]))
            p.drawRoundedRect(QtCore.QRectF(r.x(), r.y() + 9, 3, r.height() - 18), 1.5, 1.5)
        col = QtGui.QColor(c["accent"] if on else c["text"] if self._hover else c["muted"])
        pen = QtGui.QPen(col, 1.6)
        pen.setCapStyle(Qt.RoundCap); pen.setJoinStyle(Qt.RoundJoin)
        p.setPen(pen); p.setBrush(Qt.NoBrush)
        p.drawPath(_icon_path(self.icon_kind, QtCore.QRectF(r.x() + 14, r.center().y() - 9, 18, 18)))
        f = self.font()
        f.setBold(on)
        p.setFont(f)
        p.setPen(QtGui.QColor(c["accent"] if on else c["text"]))
        p.drawText(QtCore.QRectF(r.x() + 44, r.y(), r.width() - 48, r.height()),
                   Qt.AlignVCenter | Qt.AlignLeft, self.text())


class LinkHint(QtWidgets.QWidget):
    """侧边栏里 EIS 与 DRT 之间的“联动”小标记。"""

    def __init__(self):
        super().__init__()
        self.setFixedHeight(16)

    def paintEvent(self, _):
        c = theme.current()
        p = QtGui.QPainter(self)
        p.setRenderHint(QtGui.QPainter.Antialiasing)
        pen = QtGui.QPen(QtGui.QColor(c["accent"]), 1.4, Qt.DotLine)
        p.setPen(pen)
        x = 23
        p.drawLine(QtCore.QPointF(x, 0), QtCore.QPointF(x, self.height()))
        f = self.font(); f.setPointSizeF(7.5); p.setFont(f)
        p.setPen(QtGui.QColor(c["accent"]))
        p.drawText(QtCore.QRectF(x + 21, 0, 120, self.height()), Qt.AlignVCenter | Qt.AlignLeft, "↓ 结果可直接送入 DRT")


# ---------------------------------------------------------------- 页面基类
class Page(QtWidgets.QWidget):
    status = QtCore.pyqtSignal(str)
    notify = QtCore.pyqtSignal(str, str, bool)      # 标题、内容、是否成功（窗口不在前台时由托盘弹出通知）

    def __init__(self, title, desc):
        super().__init__()
        self.setObjectName("PageBody")
        outer = QtWidgets.QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        head = QtWidgets.QWidget()
        head.setObjectName("PageBody")
        hl = QtWidgets.QVBoxLayout(head)
        hl.setContentsMargins(28, 22, 28, 6)
        hl.setSpacing(4)
        self.lb_title = QtWidgets.QLabel(title); self.lb_title.setObjectName("PageTitle")
        self.lb_desc = QtWidgets.QLabel(desc); self.lb_desc.setObjectName("PageDesc"); self.lb_desc.setWordWrap(True)
        hl.addWidget(self.lb_title); hl.addWidget(self.lb_desc)
        outer.addWidget(head)

        self.scroll = QtWidgets.QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QtWidgets.QFrame.NoFrame)
        body = QtWidgets.QWidget()
        body.setObjectName("PageBody")
        self.body = QtWidgets.QVBoxLayout(body)
        self.body.setContentsMargins(28, 10, 28, 20)
        self.body.setSpacing(12)
        self.scroll.setWidget(body)
        outer.addWidget(self.scroll, 1)

    def theme_changed(self):
        pass
