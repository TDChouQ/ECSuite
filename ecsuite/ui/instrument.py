# -*- coding: utf-8 -*-
"""仪器选择：首次启动引导弹窗与状态解析。

仪器分两组（左侧导航栏也按组显示）：
- 电化学工作站（domain = "ec"）：东华、辰华 —— 方法生成、CV、EIS、DRT、EIS 拟合；
- 电池测试仪（domain = "battery"）：蓝电、新威 —— 充放电分析。
QSettings：instrument = 电化学仪器（donghua / chi，沿用旧键），battery_instrument = land / neware，domain = ec / battery。
"""
from __future__ import annotations

import os

from PyQt5 import QtCore, QtWidgets
from PyQt5.QtCore import Qt

from . import theme

INSTRUMENTS = ("donghua", "chi")
INSTRUMENT_LABELS = {
    "donghua": "东华",
    "chi": "辰华",
}
INSTRUMENT_SUBTITLES = {
    "donghua": "xlsx / txt / csv 数据，.xml 方法",
    "chi": "txt 数据，.mcr 宏",
}

DOMAINS = ("ec", "battery")
DOMAIN_LABELS = {"ec": "电化学", "battery": "电池"}
BATTERY_INSTRUMENTS = ("land", "neware")
BATTERY_LABELS = {"land": "蓝电", "neware": "新威"}
BATTERY_SUBTITLES = {
    "land": ".cex 原始数据",
    "neware": ".ndax / .nda 原始数据",
}


def normalize_domain(value) -> str:
    return "battery" if str(value or "").strip().lower() == "battery" else "ec"


def normalize_battery(value) -> str:
    return "neware" if str(value or "").strip().lower() == "neware" else "land"


def battery_label(name: str) -> str:
    return BATTERY_LABELS[normalize_battery(name)]


def domain_of(value) -> str | None:
    """仪器名属于哪一组；不认识时为 None。"""
    s = str(value or "").strip().lower()
    if s in INSTRUMENTS:
        return "ec"
    if s in BATTERY_INSTRUMENTS:
        return "battery"
    return None


def normalize_instrument(value) -> str:
    """将任意输入规范为 'donghua' 或 'chi'，未知值回退为 'donghua'。"""
    if value is None:
        return "donghua"
    s = str(value).strip().lower()
    return "chi" if s == "chi" else "donghua"


def instrument_label(name: str) -> str:
    return INSTRUMENT_LABELS[normalize_instrument(name)]


def needs_instrument_chooser(settings) -> bool:
    """是否需要在启动时弹出首次仪器选择对话框（以前选过任何一组都不再弹）。"""
    if os.environ.get("ECSUITE_INSTRUMENT", "").strip():
        return False
    if str(settings.value("domain", "")).strip().lower() in DOMAINS:
        return False
    saved = settings.value("instrument", "")
    return str(saved).strip().lower() not in INSTRUMENTS


class _InstrumentCardButton(QtWidgets.QPushButton):
    """两张大选择卡片之一（标题 + 副标题）。"""

    def __init__(self, title: str, subtitle: str, parent=None):
        super().__init__(parent)
        self.setObjectName("InstCard")
        self.setCursor(Qt.PointingHandCursor)
        self.setMinimumSize(210, 128)
        self.setSizePolicy(QtWidgets.QSizePolicy.Expanding, QtWidgets.QSizePolicy.Expanding)

        lay = QtWidgets.QVBoxLayout(self)
        lay.setContentsMargins(18, 18, 18, 18)
        lay.setSpacing(8)
        lay.setAlignment(Qt.AlignCenter)

        lb_t = QtWidgets.QLabel(title)
        lb_t.setObjectName("InstCardTitle")
        lb_t.setAlignment(Qt.AlignCenter)
        lb_t.setAttribute(Qt.WA_TransparentForMouseEvents, True)

        lb_s = QtWidgets.QLabel(subtitle)
        lb_s.setObjectName("InstCardSub")
        lb_s.setWordWrap(False)
        lb_s.setAlignment(Qt.AlignCenter)
        lb_s.setAttribute(Qt.WA_TransparentForMouseEvents, True)

        lay.addWidget(lb_t)
        lay.addWidget(lb_s)


class InstrumentChooserDialog(QtWidgets.QDialog):
    """首次启动时的仪器选择模态框：电化学工作站（东华 / 辰华）和电池测试仪（蓝电 / 新威）两组。
    直接关闭默认电化学 + 东华。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("选择仪器")
        self.setModal(True)
        self.setMinimumWidth(560)
        self.selected = "donghua"            # 电化学仪器（选电池时保持默认）
        self.domain = "ec"
        self.battery = "land"
        self.accepted_choice = False

        lay = QtWidgets.QVBoxLayout(self)
        lay.setContentsMargins(24, 22, 24, 20)
        lay.setSpacing(12)

        title = QtWidgets.QLabel("请选择您要处理的数据")
        title.setObjectName("PageTitle")
        title.setAlignment(Qt.AlignCenter)
        lay.addWidget(title)

        hint = QtWidgets.QLabel("以后随时可以在左侧导航栏顶部切换")
        hint.setProperty("muted", "true")
        hint.setAlignment(Qt.AlignCenter)
        lay.addWidget(hint)

        def group(text, sub, buttons):
            head = QtWidgets.QLabel(f"<b>{text}</b>　<span style='font-size:9pt'>{sub}</span>")
            head.setObjectName("InstGroup")
            lay.addSpacing(4)
            lay.addWidget(head)
            row = QtWidgets.QHBoxLayout()
            row.setSpacing(14)
            for b in buttons:
                row.addWidget(b, 1)
            lay.addLayout(row)

        self.bt_donghua = _InstrumentCardButton("东华", INSTRUMENT_SUBTITLES["donghua"])
        self.bt_chi = _InstrumentCardButton("辰华", INSTRUMENT_SUBTITLES["chi"])
        self.bt_land = _InstrumentCardButton("蓝电", BATTERY_SUBTITLES["land"])
        self.bt_neware = _InstrumentCardButton("新威", BATTERY_SUBTITLES["neware"])
        for b in (self.bt_donghua, self.bt_chi, self.bt_land, self.bt_neware):
            b.setMinimumSize(230, 112)
        self.bt_donghua.clicked.connect(lambda: self._choose("donghua"))
        self.bt_chi.clicked.connect(lambda: self._choose("chi"))
        self.bt_land.clicked.connect(lambda: self._choose("land"))
        self.bt_neware.clicked.connect(lambda: self._choose("neware"))
        group("电化学工作站", "方法生成、CV、原位 EIS、DRT、EIS 拟合", (self.bt_donghua, self.bt_chi))
        group("电池测试仪", "充放电循环、倍率、dQ/dV、GITT", (self.bt_land, self.bt_neware))
        lay.addSpacing(4)

        self.ck_remember = QtWidgets.QCheckBox("记住我的选择")
        self.ck_remember.setChecked(True)
        row = QtWidgets.QHBoxLayout()
        row.addStretch(1)
        row.addWidget(self.ck_remember)
        row.addStretch(1)
        lay.addLayout(row)

    def _choose(self, name: str):
        if domain_of(name) == "battery":
            self.domain, self.battery = "battery", normalize_battery(name)
        else:
            self.domain, self.selected = "ec", normalize_instrument(name)
        self.accepted_choice = True
        self.accept()


def resolve_startup_instrument(settings, parent=None, dialog_cls=InstrumentChooserDialog) -> str:
    """只返回电化学仪器（兼容旧接口）；完整结果见 resolve_startup。"""
    return resolve_startup(settings, parent, dialog_cls)[0]


def resolve_startup(settings, parent=None, dialog_cls=InstrumentChooserDialog) -> tuple[str, str, str]:
    """
    返回 (电化学仪器, 组 domain, 电池仪器)。
    启动时确定当前仪器：
    1. 若环境变量 ECSUITE_INSTRUMENT 已设置，直接使用（不弹窗）；
    2. 若 QSettings 中已有 instrument，直接使用（不弹窗）；
    3. 否则弹出选择框：若勾选“记住我的选择”，写入 QSettings；未勾选或直接关闭时不写入。
    """
    saved_inst = normalize_instrument(settings.value("instrument", "donghua"))
    saved_dom = normalize_domain(settings.value("domain", "ec"))
    saved_bat = normalize_battery(settings.value("battery_instrument", "land"))
    env = os.environ.get("ECSUITE_INSTRUMENT", "").strip()
    if env:
        if domain_of(env) == "battery":
            return saved_inst, "battery", normalize_battery(env)
        return normalize_instrument(env), "ec", saved_bat

    if not needs_instrument_chooser(settings):
        return saved_inst, saved_dom, saved_bat

    app = QtWidgets.QApplication.instance()
    if app is not None and not app.styleSheet():
        c = theme.set_current(settings.value("ui/theme", "light"))
        app.setStyleSheet(theme.build_qss(c))

    dlg = dialog_cls(parent)
    dlg.exec_()
    inst = normalize_instrument(dlg.selected)
    dom = normalize_domain(getattr(dlg, "domain", "ec"))
    bat = normalize_battery(getattr(dlg, "battery", "land"))
    if dlg.accepted_choice and dlg.ck_remember.isChecked():
        settings.setValue("domain", dom)
        if dom == "ec":
            settings.setValue("instrument", inst)
        else:
            settings.setValue("battery_instrument", bat)
        settings.sync()
    return inst, dom, bat
