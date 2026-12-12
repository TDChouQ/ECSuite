# -*- coding: utf-8 -*-
"""
启动画面。

打包成单文件 exe 时，启动分两段：
  1. 解压阶段：Python 还没运行，由 PyInstaller 的引导程序显示 assets/splash.png（静态图，
     下方一行文字显示解压进度）。这张图由本文件的 paint() 画出（tools/make_splash.py 生成）。
  2. Python 运行后：显示 SplashScreen（同样的画面，加上转动的加载圈和状态文字），
     然后关掉第 1 段的静态图，等主窗口准备好再关闭自己。
"""
import time

from PyQt5 import QtCore, QtGui, QtWidgets
from PyQt5.QtCore import Qt, QPointF, QRectF

from .. import __version__, resource_path

SIZE = (520, 300)
ACCENT = "#2F6FED"
FONT = "Microsoft YaHei UI"
# 加载圈和状态文字的位置（静态图里引导程序的进度文字也画在这里，见 ECSuite.spec 的 text_pos）
SPIN_CENTER = QPointF(52, 250)
SPIN_R = 8.0
TEXT_X, TEXT_BASELINE = 70, 255


def _font(size, bold=False):
    f = QtGui.QFont(FONT)
    f.setFamilies([FONT, "Microsoft YaHei", "Segoe UI", "Noto Sans CJK SC", "sans-serif"]) \
        if hasattr(f, "setFamilies") else None
    f.setPointSizeF(size)
    f.setBold(bold)
    return f


def _icon_pixmap(px):
    icon = QtGui.QIcon(resource_path("app.ico"))
    return icon.pixmap(px, px)


def paint_static(p, version=__version__):
    """画启动画面中不动的部分（背景、图标、名称、版本、加载圈底环）。"""
    W, H = SIZE
    p.setRenderHint(QtGui.QPainter.Antialiasing)
    p.setRenderHint(QtGui.QPainter.TextAntialiasing)
    p.setRenderHint(QtGui.QPainter.SmoothPixmapTransform)
    p.fillRect(QRectF(0, 0, W, H), QtGui.QColor("#FFFFFF"))
    grad = QtGui.QLinearGradient(0, 0, W, 0)
    grad.setColorAt(0, QtGui.QColor("#1F6E8C"))
    grad.setColorAt(1, QtGui.QColor(ACCENT))
    p.fillRect(QRectF(0, 0, W, 4), grad)
    p.setPen(QtGui.QPen(QtGui.QColor("#D9DEE7"), 1))
    p.setBrush(Qt.NoBrush)
    p.drawRect(QRectF(0.5, 0.5, W - 1, H - 1))

    pm = _icon_pixmap(192)
    p.drawPixmap(QRectF(44, 64, 96, 96), pm, QRectF(pm.rect()))

    p.setPen(QtGui.QColor("#1F2430"))
    p.setFont(_font(26, True))
    p.drawText(QRectF(162, 62, W - 200, 48), Qt.AlignLeft | Qt.AlignVCenter, "ECSuite")
    p.setPen(QtGui.QColor("#4B5563"))
    p.setFont(_font(12.5))
    p.drawText(QRectF(164, 110, W - 200, 28), Qt.AlignLeft | Qt.AlignVCenter, "电化学数据处理工具箱")
    p.setPen(QtGui.QColor("#9AA1AD"))
    p.setFont(_font(9))
    p.drawText(QRectF(164, 138, W - 200, 22), Qt.AlignLeft | Qt.AlignVCenter,
               f"版本 {version}   ·   CV · EIS · DRT · 拟合 · 充放电")

    p.setPen(QtGui.QPen(QtGui.QColor("#EEF0F4"), 1))
    p.drawLine(QPointF(44, 214.5), QPointF(W - 44, 214.5))
    p.setPen(QtGui.QColor("#9AA1AD"))
    p.setFont(_font(8.5))
    p.drawText(QRectF(44, H - 34, W - 88, 22), Qt.AlignRight | Qt.AlignVCenter, "DRT 计算基于 pyDRTtools")
    paint_spinner(p, 90.0)


def paint_spinner(p, angle):
    """加载圈：浅色底环 + 一段 100° 的蓝色弧，angle 为弧的起始角（度）。"""
    p.setRenderHint(QtGui.QPainter.Antialiasing)
    r = QRectF(SPIN_CENTER.x() - SPIN_R, SPIN_CENTER.y() - SPIN_R, 2 * SPIN_R, 2 * SPIN_R)
    p.setBrush(Qt.NoBrush)
    p.setPen(QtGui.QPen(QtGui.QColor("#E5E8EE"), 2.4))
    p.drawEllipse(r)
    pen = QtGui.QPen(QtGui.QColor(ACCENT), 2.4)
    pen.setCapStyle(Qt.RoundCap)
    p.setPen(pen)
    p.drawArc(r, int(-angle * 16), int(-100 * 16))


def render_static(scale=1.0):
    """把静态画面画成图片（scale=2 得到高分屏用的 2 倍图）。"""
    W, H = SIZE
    img = QtGui.QImage(int(W * scale), int(H * scale), QtGui.QImage.Format_RGB32)
    img.fill(QtGui.QColor("#FFFFFF"))
    p = QtGui.QPainter(img)
    p.scale(scale, scale)
    paint_static(p)
    p.end()
    return img


class SplashScreen(QtWidgets.QWidget):
    """带转动加载圈的启动画面。用法：show() → step("…") 若干次 → finish(主窗口)。"""

    def __init__(self, min_seconds=0.8):
        super().__init__(None, Qt.SplashScreen | Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint)
        self.setAttribute(Qt.WA_DeleteOnClose)
        self.setFixedSize(*SIZE)
        self.setWindowTitle("ECSuite")
        self._bg = None
        self._angle = 90.0
        self._message = "正在启动…"
        self._t0 = time.monotonic()
        self._min = min_seconds
        self._timer = QtCore.QTimer(self)
        self._timer.timeout.connect(self._tick)
        self._timer.start(16)

    def showEvent(self, e):
        # 按整个主屏幕居中（与解压阶段的静态启动图位置一致，切换时不跳动）
        scr = QtWidgets.QApplication.primaryScreen()
        if scr is not None:
            g = scr.geometry()
            self.move(g.center() - self.rect().center())
        super().showEvent(e)

    def _background(self):
        dpr = self.devicePixelRatioF()
        if self._bg is None or abs(self._bg.devicePixelRatioF() - dpr) > 1e-3:
            img = render_static(max(1.0, dpr))
            pm = QtGui.QPixmap.fromImage(img)
            pm.setDevicePixelRatio(max(1.0, dpr))
            self._bg = pm
        return self._bg

    def _tick(self):
        self._angle = (self._angle + 7.0) % 360
        self.update(QtCore.QRect(int(SPIN_CENTER.x() - SPIN_R - 4), int(SPIN_CENTER.y() - SPIN_R - 4),
                                 int(2 * SPIN_R + 8), int(2 * SPIN_R + 8)))

    def paintEvent(self, _):
        p = QtGui.QPainter(self)
        p.drawPixmap(0, 0, self._background())
        r = SPIN_R + 3
        p.fillRect(QRectF(SPIN_CENTER.x() - r, SPIN_CENTER.y() - r, 2 * r, 2 * r), QtGui.QColor("#FFFFFF"))
        paint_spinner(p, self._angle)
        p.setPen(QtGui.QColor("#6B7280"))
        p.setFont(_font(9))
        fm = QtGui.QFontMetrics(p.font())
        text = fm.elidedText(self._message, Qt.ElideRight, SIZE[0] - TEXT_X - 44)
        p.drawText(QPointF(TEXT_X, TEXT_BASELINE - fm.descent()), text)
        p.end()

    def step(self, message):
        """更新状态文字，并让加载圈转一下（下一步耗时操作开始前调用）。"""
        self._message = message
        self.repaint()
        self.pump(0.05)

    def pump(self, seconds):
        end = time.monotonic() + seconds
        app = QtWidgets.QApplication.instance()
        while True:
            app.processEvents(QtCore.QEventLoop.AllEvents, 20)
            if time.monotonic() >= end:
                break
            time.sleep(0.01)

    def finish(self, window):
        """主窗口准备好后调用：至少显示 min_seconds，避免一闪而过，然后显示主窗口并关闭自己。"""
        left = self._min - (time.monotonic() - self._t0)
        if left > 0:
            self.pump(left)
        window.show()
        window.raise_()
        window.activateWindow()
        self._timer.stop()
        self.close()


def close_bootloader_splash(text=None):
    """关闭 PyInstaller 引导程序显示的静态启动图（源码运行时什么也不做）。"""
    try:
        import pyi_splash
    except ImportError:
        return
    try:
        if text:
            pyi_splash.update_text(text)
        if pyi_splash.is_alive():
            pyi_splash.close()
    except Exception:
        pass
