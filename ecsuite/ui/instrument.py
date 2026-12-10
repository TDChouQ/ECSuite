# -*- coding: utf-8 -*-
"""仪器选择（东华 / 辰华）：首次启动引导弹窗与状态解析。"""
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
    "donghua": "导入 xlsx / txt / csv，生成 .xml 方法",
    "chi": "导入 txt，生成 .mcr 宏",
}


def normalize_instrument(value) -> str:
    """将任意输入规范为 'donghua' 或 'chi'，未知值回退为 'donghua'。"""
    if value is None:
        return "donghua"
    s = str(value).strip().lower()
    return "chi" if s == "chi" else "donghua"


def instrument_label(name: str) -> str:
    return INSTRUMENT_LABELS[normalize_instrument(name)]


def needs_instrument_chooser(settings) -> bool:
    """是否需要在启动时弹出首次仪器选择对话框。"""
    if os.environ.get("ECSUITE_INSTRUMENT", "").strip():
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
        lb_s.setWordWrap(True)
        lb_s.setAlignment(Qt.AlignCenter)
        lb_s.setAttribute(Qt.WA_TransparentForMouseEvents, True)

        lay.addWidget(lb_t)
        lay.addWidget(lb_s)


class InstrumentChooserDialog(QtWidgets.QDialog):
    """首次启动时的仪器选择模态框。直接关闭默认返回东华（donghua）。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("选择电化学工作站")
        self.setModal(True)
        self.setMinimumWidth(480)
        self.selected = "donghua"
        self.accepted_choice = False

        lay = QtWidgets.QVBoxLayout(self)
        lay.setContentsMargins(24, 22, 24, 20)
        lay.setSpacing(14)

        title = QtWidgets.QLabel("请选择您使用的电化学工作站")
        title.setObjectName("PageTitle")
        title.setAlignment(Qt.AlignCenter)
        lay.addWidget(title)

        hint = QtWidgets.QLabel("后续随时可以在左侧导航栏顶部一键切换")
        hint.setProperty("muted", "true")
        hint.setAlignment(Qt.AlignCenter)
        lay.addWidget(hint)

        cards = QtWidgets.QHBoxLayout()
        cards.setSpacing(14)
        self.bt_donghua = _InstrumentCardButton("东华", INSTRUMENT_SUBTITLES["donghua"])
        self.bt_chi = _InstrumentCardButton("辰华", INSTRUMENT_SUBTITLES["chi"])
        self.bt_donghua.clicked.connect(lambda: self._choose("donghua"))
        self.bt_chi.clicked.connect(lambda: self._choose("chi"))
        cards.addWidget(self.bt_donghua, 1)
        cards.addWidget(self.bt_chi, 1)
        lay.addLayout(cards)

        self.ck_remember = QtWidgets.QCheckBox("记住我的选择")
        self.ck_remember.setChecked(True)
        row = QtWidgets.QHBoxLayout()
        row.addStretch(1)
        row.addWidget(self.ck_remember)
        row.addStretch(1)
        lay.addLayout(row)

    def _choose(self, name: str):
        self.selected = normalize_instrument(name)
        self.accepted_choice = True
        self.accept()


def resolve_startup_instrument(settings, parent=None, dialog_cls=InstrumentChooserDialog) -> str:
    """
    启动时确定当前仪器：
    1. 若环境变量 ECSUITE_INSTRUMENT 已设置，直接使用（不弹窗）；
    2. 若 QSettings 中已有 instrument，直接使用（不弹窗）；
    3. 否则弹出选择框：若勾选“记住我的选择”，写入 QSettings；未勾选或直接关闭时不写入。
    """
    env = os.environ.get("ECSUITE_INSTRUMENT", "").strip()
    if env:
        return normalize_instrument(env)

    saved = settings.value("instrument", "")
    if str(saved).strip().lower() in INSTRUMENTS:
        return normalize_instrument(saved)

    app = QtWidgets.QApplication.instance()
    if app is not None and not app.styleSheet():
        c = theme.set_current(settings.value("ui/theme", "light"))
        app.setStyleSheet(theme.build_qss(c))

    dlg = dialog_cls(parent)
    dlg.exec_()
    inst = normalize_instrument(dlg.selected)
    if dlg.accepted_choice and dlg.ck_remember.isChecked():
        settings.setValue("instrument", inst)
        settings.sync()
    return inst
