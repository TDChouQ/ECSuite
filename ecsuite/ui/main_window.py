# -*- coding: utf-8 -*-
"""主窗口：左侧导航 + 右侧页面，浅色 / 深色主题切换。"""
import os

from PyQt5 import QtCore, QtGui, QtWidgets
from PyQt5.QtCore import Qt

from .. import APP_TITLE, __version__, resource_path
from . import theme
from .instrument import INSTRUMENT_LABELS, instrument_label, normalize_instrument
from .widgets import NavButton, LinkHint, Msg
from .workers import DrtLoader
from .pages.cv_page import CVPage
from .pages.diffusion_page import DiffusionPage
from .pages.eis_page import EISPage
from .pages.drt_page import DRTPage
from .pages.fit_page import FitPage
from .pages.method_page import MethodPage


def make_settings():
    """用户设置。环境变量 ECSUITE_SETTINGS 可指定一个 ini 文件（测试用）。"""
    ini = os.environ.get("ECSUITE_SETTINGS")
    if ini:
        return QtCore.QSettings(ini, QtCore.QSettings.IniFormat)
    return QtCore.QSettings("ECSuite", "ECSuite")


def app_icon():
    for name in ("app.ico", "app_44.png"):
        p = resource_path(name)
        if os.path.exists(p):
            return QtGui.QIcon(p)
    return QtGui.QIcon()


class MainWindow(QtWidgets.QWidget):
    PAGES = ("method", "cv", "diffusion", "eis", "drt", "fit")
    instrument_changed = QtCore.pyqtSignal(str)

    def __init__(self, settings=None, instrument=None):
        super().__init__()
        self.settings = settings or make_settings()
        if instrument is not None:
            init_inst = normalize_instrument(instrument)
        elif os.environ.get("ECSUITE_INSTRUMENT", "").strip():
            init_inst = normalize_instrument(os.environ["ECSUITE_INSTRUMENT"])
        else:
            init_inst = normalize_instrument(self.settings.value("instrument", "donghua"))
        self._instrument = init_inst

        self.setObjectName("Root")
        self.setWindowTitle(f"{APP_TITLE} — {instrument_label(self._instrument)}")
        self.setWindowIcon(app_icon())
        self.setMinimumSize(980, 680)

        root = QtWidgets.QHBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        # ---------------- 页面
        self.method_page = MethodPage(self.settings, instrument=self._instrument)
        self.drt_page = DRTPage(self.settings)
        self.fit_page = FitPage(self.settings)
        self.cv_page = CVPage(self.settings, instrument=self._instrument)
        self.diff_page = DiffusionPage(self.settings)
        self.eis_page = EISPage(self.settings, self.drt_page.params_with_summary, self.drt_page.want_origin,
                                instrument=self._instrument)
        self.pages = dict(method=self.method_page, cv=self.cv_page, diffusion=self.diff_page,
                          eis=self.eis_page, drt=self.drt_page, fit=self.fit_page)

        # ---------------- 侧边栏
        side = QtWidgets.QFrame()
        side.setObjectName("Sidebar")
        side.setFixedWidth(216)
        sl = QtWidgets.QVBoxLayout(side)
        sl.setContentsMargins(12, 18, 12, 12)
        sl.setSpacing(4)

        brand = QtWidgets.QHBoxLayout()
        brand.setContentsMargins(6, 0, 0, 0)
        brand.setSpacing(10)
        logo = QtWidgets.QLabel()
        pm = QtGui.QPixmap(resource_path("app_44.png"))
        if not pm.isNull():
            logo.setPixmap(pm.scaled(36, 36, Qt.KeepAspectRatio, Qt.SmoothTransformation))
        names = QtWidgets.QVBoxLayout(); names.setSpacing(0)
        n1 = QtWidgets.QLabel("ECSuite"); n1.setObjectName("AppName")
        n2 = QtWidgets.QLabel("电化学数据处理工具箱"); n2.setObjectName("AppSub")
        names.addWidget(n1); names.addWidget(n2)
        brand.addWidget(logo); brand.addLayout(names, 1)
        sl.addLayout(brand)
        sl.addSpacing(12)

        # 仪器切换按钮（随时点击切换东华 / 辰华）
        self.bt_instrument = QtWidgets.QPushButton(f"当前仪器：{instrument_label(self._instrument)} ⇄")
        self.bt_instrument.setObjectName("InstSwitch")
        self.bt_instrument.setCursor(Qt.PointingHandCursor)
        self.bt_instrument.setToolTip("点击在东华与辰华工作站模式之间切换")
        self.bt_instrument.clicked.connect(self.toggle_instrument)
        sl.addWidget(self.bt_instrument)
        sl.addSpacing(12)

        def section(text):
            lb = QtWidgets.QLabel(text); lb.setObjectName("NavSection")
            sl.addWidget(lb)
            sl.addSpacing(2)

        self.nav = {}
        group = QtWidgets.QButtonGroup(self)
        group.setExclusive(True)

        def nav(key, text, icon):
            b = NavButton(text, icon)
            b.clicked.connect(lambda: self.show_page(key))
            group.addButton(b)
            self.nav[key] = b
            sl.addWidget(b)

        section("实验方法")
        nav("method", "方法生成器", "method")
        sl.addSpacing(12)
        section("循环伏安")
        nav("cv", "CV 分段导出", "cv")
        nav("diffusion", "扩散系数计算", "diffusion")
        sl.addSpacing(12)
        section("阻抗谱")
        nav("eis", "原位 EIS 分段", "eis")
        sl.addWidget(LinkHint())
        nav("drt", "DRT 分析", "drt")
        nav("fit", "EIS 拟合", "fit")
        sl.addStretch(1)

        self.bt_theme = NavButton("深色模式", "moon", checkable=False)
        self.bt_theme.clicked.connect(self.toggle_theme)
        sl.addWidget(self.bt_theme)
        ver = QtWidgets.QLabel(f"v{__version__}  ·  DRT 基于 pyDRTtools"); ver.setObjectName("Version")
        ver.setContentsMargins(8, 6, 0, 0)
        sl.addWidget(ver)
        root.addWidget(side)

        # ---------------- 右侧
        right = QtWidgets.QVBoxLayout()
        right.setContentsMargins(0, 0, 0, 0)
        right.setSpacing(0)
        self.stack = QtWidgets.QStackedWidget()
        for key in self.PAGES:
            self.stack.addWidget(self.pages[key])
        right.addWidget(self.stack, 1)
        footer = QtWidgets.QFrame(); footer.setObjectName("Footer"); footer.setFixedHeight(28)
        fl = QtWidgets.QHBoxLayout(footer); fl.setContentsMargins(28, 0, 28, 0)
        self.lb_status = QtWidgets.QLabel("就绪"); self.lb_status.setObjectName("Status")
        self.lb_inst = QtWidgets.QLabel(f"当前仪器：{instrument_label(self._instrument)}")
        self.lb_inst.setObjectName("Status")
        fl.addWidget(self.lb_status, 1)
        fl.addWidget(self.lb_inst)
        right.addWidget(footer)
        root.addLayout(right, 1)

        # ---------------- 页面之间的联动
        for p in self.pages.values():
            p.status.connect(self.set_status)
            p.notify.connect(self._notify)
        self.cv_page.send_to_diffusion.connect(self._cv_to_diffusion)
        self.cv_page.request_switch_instrument.connect(self.set_instrument)
        self.eis_page.send_to_drt.connect(self._eis_to_drt)
        self.eis_page.send_to_fit.connect(self._eis_to_fit)
        self.eis_page.goto_drt.connect(lambda: self.show_page("drt"))
        self.eis_page.request_switch_instrument.connect(self.set_instrument)
        self.drt_page.back_to_eis.connect(lambda: self.show_page("eis"))
        self.fit_page.back_to_eis.connect(lambda: self.show_page("eis"))
        self.drt_page.params_changed.connect(self.eis_page.refresh_params_summary)

        # ---------------- 主题、窗口大小
        self.apply_theme(self.settings.value("ui/theme", "light"))
        geo = self.settings.value("ui/geometry")
        if geo is not None:
            self.restoreGeometry(geo)
        else:
            self.resize(1180, 800)
        page = self.settings.value("ui/page", "eis")
        self.show_page(page if page in self.pages else "eis")

        # ---------------- 后台加载 DRT 计算模块
        self.loader = DrtLoader(self)
        self.loader.loaded.connect(self._drt_loaded)
        self.loader.failed.connect(self.drt_page.core_failed)
        self.loader.start()

        # ---------------- 右下角托盘图标
        self._quitting = False
        self._tray_hint_shown = False
        self._build_tray()

    # ---------- 仪器切换
    @property
    def instrument(self) -> str:
        return self._instrument

    def set_instrument(self, name: str, save: bool = True):
        inst = normalize_instrument(name)
        changed = inst != self._instrument
        self._instrument = inst
        if save:
            self.settings.setValue("instrument", inst)
        label = instrument_label(inst)
        self.bt_instrument.setText(f"当前仪器：{label} ⇄")
        self.setWindowTitle(f"{APP_TITLE} — {label}")
        self.lb_inst.setText(f"当前仪器：{label}")
        for page in (self.method_page, self.cv_page, self.eis_page):
            page.set_instrument(inst)
        if changed:
            self.instrument_changed.emit(inst)

    def toggle_instrument(self):
        self.set_instrument("chi" if self._instrument == "donghua" else "donghua", save=True)

    # ---------- 导航
    def show_page(self, key):
        self.stack.setCurrentWidget(self.pages[key])
        self.nav[key].setChecked(True)
        self.current = key
        if key == "eis":
            self.eis_page.refresh_params_summary()

    def _cv_to_diffusion(self, path, scan_rate=None):
        self.diff_page.set_extrema(path, scan_rate=scan_rate)
        self.show_page("diffusion")

    def _eis_to_drt(self, info):
        self.drt_page.receive_link(info)
        self.show_page("drt")

    def _eis_to_fit(self, info):
        self.fit_page.receive_link(info)
        self.show_page("fit")

    def _drt_loaded(self, core):
        self.drt_page.set_core(core)
        self.eis_page.set_drt_core(core)

    # ---------- 主题
    def apply_theme(self, name):
        c = theme.set_current(name)
        QtWidgets.QApplication.instance().setStyleSheet(theme.build_qss(c))
        dark = c["name"] == "dark"
        self.bt_theme.setText("浅色模式" if dark else "深色模式")
        self.bt_theme.set_icon("sun" if dark else "moon")
        self.settings.setValue("ui/theme", c["name"])
        if hasattr(self, "tray"):
            self._sync_tray_menu()
        for p in self.pages.values():
            p.theme_changed()
        self.update()

    def toggle_theme(self):
        self.apply_theme("light" if theme.current()["name"] == "dark" else "dark")

    # ---------- 托盘
    @staticmethod
    def tray_available():
        return QtWidgets.QSystemTrayIcon.isSystemTrayAvailable()

    def _build_tray(self):
        self.tray = QtWidgets.QSystemTrayIcon(app_icon(), self)
        menu = QtWidgets.QMenu(self)
        self.act_toggle = menu.addAction("显示主窗口", self.toggle_window)
        menu.addSeparator()
        for key, text in (("cv", "CV 分段导出"), ("diffusion", "扩散系数计算"),
                          ("eis", "原位 EIS 分段"), ("drt", "DRT 分析"), ("fit", "EIS 拟合")):
            menu.addAction(text, lambda k=key: self.show_from_tray(k))
        menu.addSeparator()
        self.act_theme = menu.addAction("", self.toggle_theme)
        self.act_to_tray = menu.addAction("关闭窗口时最小化到托盘")
        self.act_to_tray.setCheckable(True)
        self.act_to_tray.setChecked(self.settings.value("ui/close_to_tray", False, type=bool))
        self.act_to_tray.toggled.connect(lambda on: self.settings.setValue("ui/close_to_tray", on))
        menu.addSeparator()
        menu.addAction("退出 ECSuite", self.quit_app)
        menu.aboutToShow.connect(self._sync_tray_menu)
        self.tray_menu = menu
        self.tray.setContextMenu(menu)
        self.tray.activated.connect(self._tray_activated)
        self.tray.messageClicked.connect(lambda: self.show_from_tray())
        self.act_to_tray.setEnabled(self.tray_available())
        self._update_tray_tooltip(self.lb_status.text())
        self._sync_tray_menu()
        if self.tray_available():
            self.tray.show()

    def set_status(self, text):
        """底部状态栏文字，同时更新托盘图标的提示。"""
        self.lb_status.setText(text)
        if hasattr(self, "tray"):
            self._update_tray_tooltip(text)

    def _update_tray_tooltip(self, status):
        self.tray.setToolTip(f"ECSuite {__version__}\n{status}")

    def _sync_tray_menu(self):
        visible = self.isVisible() and not self.isMinimized()
        self.act_toggle.setText("隐藏到托盘" if visible else "显示主窗口")
        dark = theme.current()["name"] == "dark"
        self.act_theme.setText("切换到浅色模式" if dark else "切换到深色模式")

    def _tray_activated(self, reason):
        if reason in (QtWidgets.QSystemTrayIcon.Trigger, QtWidgets.QSystemTrayIcon.DoubleClick):
            self.toggle_window()

    def toggle_window(self):
        if self.isVisible() and not self.isMinimized() and self.isActiveWindow():
            self.hide()
        else:
            self.show_from_tray()

    def show_from_tray(self, page=None):
        if page:
            self.show_page(page)
        if self.isMinimized():
            self.showNormal()
        self.show()
        self.raise_()
        self.activateWindow()

    def _notify(self, title, text, ok):
        """任务完成时：窗口不在前台就从托盘弹出通知。"""
        if not self.tray.isVisible():
            return
        if self.isVisible() and not self.isMinimized() and self.isActiveWindow():
            return
        icon = QtWidgets.QSystemTrayIcon.Information if ok else QtWidgets.QSystemTrayIcon.Warning
        self.tray.showMessage(title, text, icon, 8000)

    def quit_app(self):
        """真正退出（托盘菜单“退出”）：仍会确认正在进行的任务。"""
        self._quitting = True
        if self._running():
            self.show_from_tray()                       # 让确认对话框出现在看得见的窗口上
        if not self.close():
            self._quitting = False

    # ---------- 关闭
    def _running(self):
        return [w for w in (self.cv_page.worker, self.eis_page.worker, self.drt_page.worker, self.fit_page.worker)
                if w is not None and w.isRunning()]

    def closeEvent(self, e):
        if (not self._quitting and self.act_to_tray.isChecked() and self.tray.isVisible()):
            # 关闭窗口时最小化到托盘：程序和正在进行的任务继续运行
            e.ignore()
            self.hide()
            if not self._tray_hint_shown:
                self._tray_hint_shown = True
                self.tray.showMessage("ECSuite 仍在运行", "已最小化到右下角托盘。点托盘图标打开，右键可以退出。",
                                      QtWidgets.QSystemTrayIcon.Information, 5000)
            return
        running = self._running()
        if running:
            if not Msg.ask(self, "还在处理中，确定要退出吗？", "正在处理"):
                self._quitting = False
                e.ignore()
                return
            for w in running:
                w.stop()
            for w in running:
                w.wait(30000)
        if self.loader.isRunning():
            self.loader.wait(60000)
        self.settings.setValue("ui/geometry", self.saveGeometry())
        self.settings.setValue("ui/page", self.current)
        self.settings.sync()
        self.tray.hide()
        e.accept()
        app = QtWidgets.QApplication.instance()
        if app is not None and not app.quitOnLastWindowClosed():
            QtCore.QTimer.singleShot(0, app.quit)
