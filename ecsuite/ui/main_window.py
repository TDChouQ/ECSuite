# -*- coding: utf-8 -*-
"""主窗口：左侧导航 + 右侧页面，浅色 / 深色主题切换。"""
import os

from PyQt5 import QtCore, QtGui, QtWidgets
from PyQt5.QtCore import Qt

from .. import APP_TITLE, __version__, resource_path
from ..core import figio
from . import theme
from .instrument import (DOMAIN_LABELS, INSTRUMENT_LABELS, battery_label, domain_of, instrument_label,
                         normalize_battery, normalize_domain, normalize_instrument)
from .widgets import NavButton, LinkHint, Msg, button
from .figure_menu import FigureMenu
from .project_ui import ProjectController
from .update_check import UpdateChecker
from .workers import DrtLoader
from .pages.arrhenius_page import ArrheniusPage
from .pages.battery_method_page import BatteryMethodPage
from .pages.cv_page import CVPage
from .pages.cycler_page import TABS as CYCLER_TABS, VIEW_ICONS as CYCLER_ICONS, VIEW_KEYS as CYCLER_VIEWS, CyclerPage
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


LICENSE_TEXT = (
    f"<b>ECSuite v{__version__}</b>，Copyright (C) 2026 TDChouQ<br><br>"
    "自由软件，按 GNU 通用公共许可证第 3 版（GPL-3.0）发布：可以自由使用、修改和分发；"
    "把修改过的版本发给别人时，也要按同一许可证提供源代码。<br>"
    "本程序<b>没有任何担保</b>，使用结果请自行核对。<br><br>"
    'DRT 计算使用 pyDRTtools（MIT 许可），发表结果时请引用其文献，见教程“引用”一节。<br><br>'
    '<a href="https://github.com/TDChouQ/ECSuite">源代码</a>　'
    '<a href="https://github.com/TDChouQ/ECSuite/blob/main/LICENSE">许可证全文</a>　'
    '<a href="https://github.com/TDChouQ/ECSuite/blob/main/THIRD_PARTY_NOTICES.md">第三方许可</a>')


class MainWindow(QtWidgets.QWidget):
    PAGES = ("method", "cv", "diffusion", "eis", "drt", "fit", "arrhenius", "bmethod", "cycler")
    instrument_changed = QtCore.pyqtSignal(str)

    # 两组页面：电化学工作站 / 电池测试仪。充放电分析页的各个视图在侧边栏里各占一项，
    # 键写成 "cycler/<视图>"（见 cycler_page.VIEW_KEYS）；show_page("cycler") 打开它当前的视图。
    DOMAIN_PAGES = {"ec": ("method", "cv", "diffusion", "eis", "drt", "fit", "arrhenius"),
                    "battery": ("bmethod", "cycler")}
    DOMAIN_HOME = {"ec": "eis", "battery": "cycler"}

    def __init__(self, settings=None, instrument=None, domain=None, battery=None):
        super().__init__()
        self.settings = settings or make_settings()
        env = os.environ.get("ECSUITE_INSTRUMENT", "").strip()
        if instrument is not None:
            init_inst = normalize_instrument(instrument)
        elif env and domain_of(env) != "battery":
            init_inst = normalize_instrument(env)
        else:
            init_inst = normalize_instrument(self.settings.value("instrument", "donghua"))
        self._instrument = init_inst
        if domain is None:
            domain = "battery" if env and domain_of(env) == "battery" else self.settings.value("domain", "ec")
        self._domain = normalize_domain(domain)
        if battery is None:
            battery = env if domain_of(env) == "battery" else self.settings.value("battery_instrument", "land")
        self._battery = normalize_battery(battery)

        self.setObjectName("Root")
        self.setWindowTitle(f"{APP_TITLE} — {self._inst_label()}")
        self.setWindowIcon(app_icon())
        self.setMinimumSize(980, 680)

        root = QtWidgets.QHBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        # ---------------- 页面
        self.method_page = MethodPage(self.settings, instrument=self._instrument)
        self.drt_page = DRTPage(self.settings)
        self.fit_page = FitPage(self.settings)
        self.arr_page = ArrheniusPage(self.settings)
        self.cycler_page = CyclerPage(self.settings, instrument=self._battery)
        view = self.settings.value("ui/cycler_view", "")
        if view in CYCLER_VIEWS:
            self.cycler_page.show_view(view)
        self.bmethod_page = BatteryMethodPage(self.settings, instrument=self._battery)
        self.cv_page = CVPage(self.settings, instrument=self._instrument)
        self.diff_page = DiffusionPage(self.settings)
        self.eis_page = EISPage(self.settings, self.drt_page.params_with_summary, self.drt_page.want_origin,
                                instrument=self._instrument)
        self.pages = dict(method=self.method_page, cv=self.cv_page, diffusion=self.diff_page,
                          eis=self.eis_page, drt=self.drt_page, fit=self.fit_page, arrhenius=self.arr_page, bmethod=self.bmethod_page,
                          cycler=self.cycler_page)

        # ---------------- 侧边栏
        side = QtWidgets.QFrame()
        side.setObjectName("Sidebar")
        side.setFixedWidth(216)
        sl = QtWidgets.QVBoxLayout(side)
        sl.setContentsMargins(12, 14, 12, 10)
        sl.setSpacing(2)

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
        sl.addSpacing(8)

        # 两组切换：电化学工作站 / 电池测试仪
        seg = QtWidgets.QHBoxLayout()
        seg.setSpacing(0)
        self.bt_domain = {}
        dgroup = QtWidgets.QButtonGroup(self)
        dgroup.setExclusive(True)
        for k, (dom, text) in enumerate(DOMAIN_LABELS.items()):
            b = QtWidgets.QPushButton(text)
            b.setObjectName("ModeSeg")
            b.setProperty("pos", "left" if k == 0 else "right")
            b.setCheckable(True)
            b.setCursor(Qt.PointingHandCursor)
            b.setToolTip("电化学工作站：东华、辰华" if dom == "ec" else "电池测试仪：蓝电、新威")
            b.clicked.connect(lambda _=False, d=dom: self.set_domain(d))
            dgroup.addButton(b)
            seg.addWidget(b, 1)
            self.bt_domain[dom] = b
        sl.addLayout(seg)
        sl.addSpacing(4)

        # 仪器切换按钮（在本组的两台仪器之间切换：东华 / 辰华，蓝电 / 新威）
        self.bt_instrument = QtWidgets.QPushButton()
        self.bt_instrument.setObjectName("InstSwitch")
        self.bt_instrument.setCursor(Qt.PointingHandCursor)
        self.bt_instrument.clicked.connect(self.toggle_instrument)
        sl.addWidget(self.bt_instrument)
        sl.addSpacing(8)

        self.nav = {}
        self.nav_box = {}
        group = QtWidgets.QButtonGroup(self)
        group.setExclusive(True)
        box_lay = {}
        for dom in DOMAIN_LABELS:
            w = QtWidgets.QWidget()
            lay = QtWidgets.QVBoxLayout(w)
            lay.setContentsMargins(0, 0, 0, 0)
            lay.setSpacing(2)
            self.nav_box[dom] = w
            box_lay[dom] = lay
            sl.addWidget(w)

        def section(dom, text, gap=True):
            if gap:
                box_lay[dom].addSpacing(8)
            lb = QtWidgets.QLabel(text); lb.setObjectName("NavSection")
            box_lay[dom].addWidget(lb)
            box_lay[dom].addSpacing(1)

        def nav(dom, key, text, icon):
            b = NavButton(text, icon)
            b.clicked.connect(lambda: self.show_page(key))
            group.addButton(b)
            self.nav[key] = b
            box_lay[dom].addWidget(b)

        section("ec", "实验方法", gap=False)
        nav("ec", "method", "方法生成器", "method")
        section("ec", "循环伏安")
        nav("ec", "cv", "CV 分段导出", "cv")
        nav("ec", "diffusion", "扩散系数计算", "diffusion")
        section("ec", "阻抗谱")
        nav("ec", "eis", "原位 EIS 分段", "eis")
        box_lay["ec"].addWidget(LinkHint())
        nav("ec", "drt", "DRT 分析", "drt")
        nav("ec", "fit", "EIS 拟合", "fit")
        nav("ec", "arrhenius", "活化能", "arrhenius")
        section("battery", "实验方法", gap=False)
        nav("battery", "bmethod", "方法生成器", "method")
        section("battery", "充放电分析")
        for vkey, text, icon in zip(CYCLER_VIEWS, CYCLER_TABS, CYCLER_ICONS):
            nav("battery", f"cycler/{vkey}", text, icon)
        sl.addStretch(1)

        self._suppress_settings_save = False
        self.figure_menu = FigureMenu(self.settings, lambda t: self.set_status(t), self)
        self.set_paper_formats(str(self.settings.value("figure/batch_formats", "") or "").split(","), save=False)
        self.project = ProjectController(self)
        sl.addWidget(self.project.bt_project)

        self.bt_theme = NavButton("深色模式", "moon", checkable=False)
        self.bt_theme.clicked.connect(self.toggle_theme)
        sl.addWidget(self.bt_theme)
        ver = QtWidgets.QLabel(f"v{__version__}  ·  DRT 基于 pyDRTtools"); ver.setObjectName("Version")
        ver.setContentsMargins(8, 4, 0, 0)
        sl.addWidget(ver)
        self.bt_license = button("许可证", "link", on_click=self.show_license)
        self.updater = UpdateChecker(self)               # 由 main.py 启动自动检查；测试和截图时不联网
        links = QtWidgets.QHBoxLayout()
        links.setContentsMargins(4, 0, 0, 0)
        links.setSpacing(10)
        links.addWidget(self.bt_license)
        links.addWidget(self.updater.bt_check)
        links.addStretch(1)
        sl.addLayout(links)
        root.addWidget(side)

        # ---------------- 右侧
        right = QtWidgets.QVBoxLayout()
        right.setContentsMargins(0, 0, 0, 0)
        right.setSpacing(0)
        self.stack = QtWidgets.QStackedWidget()
        for key in self.PAGES:
            self.stack.addWidget(self.pages[key])
        right.addWidget(self.updater.bar)
        right.addWidget(self.stack, 1)
        footer = QtWidgets.QFrame(); footer.setObjectName("Footer"); footer.setFixedHeight(28)
        fl = QtWidgets.QHBoxLayout(footer); fl.setContentsMargins(28, 0, 28, 0)
        self.lb_status = QtWidgets.QLabel("就绪"); self.lb_status.setObjectName("Status")
        self.lb_inst = QtWidgets.QLabel(f"当前仪器：{self._inst_label()}")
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
        self.fit_page.send_to_arrhenius.connect(self._fit_to_arrhenius)
        self.arr_page.back_to_fit.connect(lambda: self.show_page("fit"))
        self.drt_page.params_changed.connect(self.eis_page.refresh_params_summary)
        self.cycler_page.view_changed.connect(self._on_cycler_view)

        # ---------------- 主题、窗口大小
        self.apply_theme(self.settings.value("ui/theme", "light"))
        geo = self.settings.value("ui/geometry")
        if geo is not None:
            self.restoreGeometry(geo)
        else:
            self.resize(1180, 800)
        page = self.settings.value(f"ui/page_{self._domain}", self.settings.value("ui/page", ""))
        if page not in self.DOMAIN_PAGES[self._domain]:
            page = self.DOMAIN_HOME[self._domain]
        self._sync_instrument_ui()
        self.show_page(page)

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

    @property
    def domain(self) -> str:
        return self._domain

    @property
    def battery_instrument(self) -> str:
        return self._battery

    def _inst_label(self) -> str:
        return battery_label(self._battery) if self._domain == "battery" else instrument_label(self._instrument)

    def _sync_instrument_ui(self):
        label = self._inst_label()
        self.bt_instrument.setText(f"当前仪器：{label} ⇄")
        self.bt_instrument.setToolTip("点击在蓝电与新威之间切换" if self._domain == "battery"
                                      else "点击在东华与辰华工作站之间切换")
        proj_name = self.project.name if hasattr(self, "project") else ""
        self.setWindowTitle(f"{APP_TITLE} — {label} — {proj_name}" if proj_name else f"{APP_TITLE} — {label}")
        self.lb_inst.setText(f"当前仪器：{label}")
        for dom, w in self.nav_box.items():
            w.setVisible(dom == self._domain)
        self.bt_domain[self._domain].setChecked(True)

    def set_domain(self, dom: str, save: bool = True, page: str | None = None):
        """切换组（电化学 / 电池）：侧边栏只显示本组页面，回到本组上次打开的页面。"""
        dom = normalize_domain(dom)
        if save and not self._suppress_settings_save:
            self.settings.setValue("domain", dom)
        if dom != self._domain:
            self._domain = dom
            self._sync_instrument_ui()
            if page is None and not self._suppress_settings_save:
                last = self.settings.value(f"ui/page_{dom}", "")
                page = last if last in self.DOMAIN_PAGES[dom] else self.DOMAIN_HOME[dom]
        else:
            self._sync_instrument_ui()
        if page is not None:
            self.show_page(page, save=save)

    def set_instrument(self, name: str, save: bool = True):
        """切换仪器；蓝电 / 新威会同时切到“电池”组，东华 / 辰华只改电化学仪器。"""
        if domain_of(name) == "battery":
            bat = normalize_battery(name)
            changed = bat != self._battery
            self._battery = bat
            if save:
                self.settings.setValue("battery_instrument", bat)
            self.cycler_page.set_instrument(bat)
            self.bmethod_page.set_instrument(bat)
            if self._domain != "battery":
                self.set_domain("battery", save=save)
            self._sync_instrument_ui()
            if changed:
                self.instrument_changed.emit(bat)
            return
        inst = normalize_instrument(name)
        changed = inst != self._instrument
        self._instrument = inst
        if save:
            self.settings.setValue("instrument", inst)
        self._sync_instrument_ui()
        for page in (self.method_page, self.cv_page, self.eis_page):
            page.set_instrument(inst)
        if changed:
            self.instrument_changed.emit(inst)

    def toggle_instrument(self):
        if self._domain == "battery":
            self.set_instrument("neware" if self._battery == "land" else "land", save=True)
        else:
            self.set_instrument("chi" if self._instrument == "donghua" else "donghua", save=True)

    # ---------- 导航
    def show_page(self, key, save: bool = True):
        """打开页面。key 是 PAGES 之一，或 "cycler/<视图>"（充放电分析的某个视图）。"""
        key, _, view = key.partition("/")
        dom = next(d for d, keys in self.DOMAIN_PAGES.items() if key in keys)
        persist = save and not self._suppress_settings_save
        if dom != self._domain:                       # 打开另一组的页面时自动换组
            self._domain = dom
            if persist:
                self.settings.setValue("domain", dom)
            self._sync_instrument_ui()
        if view:
            self.cycler_page.show_view(view)
        self.stack.setCurrentWidget(self.pages[key])
        self.current = key
        self.nav_button(key).setChecked(True)
        if persist:
            self.settings.setValue(f"ui/page_{dom}", key)
        if key == "eis":
            self.eis_page.refresh_params_summary()

    def nav_button(self, key):
        """页面在侧边栏里的按钮；充放电分析页是它当前视图的那一项。"""
        if key == "cycler":
            key = f"cycler/{self.cycler_page.view()}"
        return self.nav[key]

    def _on_cycler_view(self, view):
        if not self._suppress_settings_save:
            self.settings.setValue("ui/cycler_view", view)
        if getattr(self, "current", None) == "cycler":
            self.nav[f"cycler/{view}"].setChecked(True)

    def _cv_to_diffusion(self, path, scan_rate=None):
        self.diff_page.set_extrema(path, scan_rate=scan_rate)
        self.show_page("diffusion")

    def _eis_to_drt(self, info):
        self.drt_page.receive_link(info)
        self.show_page("drt")

    def _eis_to_fit(self, info):
        self.fit_page.receive_link(info)
        self.show_page("fit")

    def _fit_to_arrhenius(self, info):
        self.arr_page.receive_fit(info)
        self.show_page("arrhenius")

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

    def show_license(self):
        box = QtWidgets.QMessageBox(self)
        box.setWindowTitle("许可证")
        box.setTextFormat(Qt.RichText)
        box.setText(LICENSE_TEXT)
        box.setTextInteractionFlags(Qt.TextBrowserInteraction)
        box.addButton("知道了", QtWidgets.QMessageBox.AcceptRole)
        box.exec_()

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
                          ("eis", "原位 EIS 分段"), ("drt", "DRT 分析"), ("fit", "EIS 拟合"),
                          ("bmethod", "电池测试程序生成"), ("cycler", "充放电分析")):
            menu.addAction(text, lambda k=key: self.show_from_tray(k))
        menu.addSeparator()
        self.act_theme = menu.addAction("", self.toggle_theme)
        self.act_to_tray = menu.addAction("关闭窗口时最小化到托盘")
        self.act_to_tray.setCheckable(True)
        self.act_to_tray.setChecked(self.settings.value("ui/close_to_tray", False, type=bool))
        self.act_to_tray.toggled.connect(lambda on: self.settings.setValue("ui/close_to_tray", on))
        self.act_update = menu.addAction("自动检查更新")
        self.act_update.setCheckable(True)
        self.act_update.toggled.connect(self.updater.set_auto)
        menu.addAction("检查更新…", self._check_update_from_tray)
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
        self.act_update.setChecked(self.updater.auto)

    def _check_update_from_tray(self):
        self.show_from_tray()
        self.updater.check(manual=True)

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
        return [w for w in (self.cv_page.worker, self.eis_page.worker, self.drt_page.worker, self.fit_page.worker,
                                  self.cycler_page.worker, self.cv_page.loop_card.worker,
                                  self.cv_page.kin_card.worker)
                if w is not None and w.isRunning()]

    def contextMenuEvent(self, e):
        if self.figure_menu.popup(e.globalPos()):
            e.accept()
        else:
            super().contextMenuEvent(e)

    def set_paper_formats(self, formats, save=True):
        """导出结果时另存哪些格式的论文图（pdf / svg），对各页的导出都有效。"""
        figio.set_paper_formats(formats)
        if save:
            self.settings.setValue("figure/batch_formats", ",".join(figio.paper_formats()))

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
            self.cycler_page._timer.stop()
            for w in running:
                w.stop()
            for w in running:
                w.wait(30000)
        if self.project.current_path and self.project.dirty():
            if Msg.ask_switch(self, f"工程“{self.project.name}”有还没保存的改动。", yes_text="保存并退出",
                              no_text="不保存，直接退出", title="退出") and not self.project.save():
                self._quitting = False
                e.ignore()
                return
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
