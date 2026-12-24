# -*- coding: utf-8 -*-
"""浅色 / 深色主题：一张调色板 → 生成整套 QSS。自绘控件通过 current() 取当前颜色。"""
import os
import tempfile

from PyQt5 import QtCore, QtGui

UI_FONT = '"Microsoft YaHei UI", "Microsoft YaHei", "PingFang SC", "Noto Sans CJK SC", sans-serif'
MONO_FONT = '"Cascadia Mono", "Consolas", "Noto Sans Mono CJK SC", "DejaVu Sans Mono", monospace'

PALETTES = {
    "light": dict(
        name="light",
        bg="#F3F5F9", sidebar="#FFFFFF", card="#FFFFFF", border="#E2E6ED", border_strong="#CBD2DC",
        text="#1F2430", muted="#6B7280", faint="#9AA1AD",
        accent="#2F6FED", accent_hover="#2460D8", accent_press="#1C4FBA", accent_soft="#EAF1FF",
        on_accent="#FFFFFF",
        input="#FFFFFF", input_disabled="#F1F3F6", log="#F8F9FB", hover="#F0F3F8",
        danger="#D64545", danger_hover="#C03A3A", success="#1E9E6A", warn="#B7791F",
        warn_bg="#FEF8E7", warn_border="#E6B84C",
        banner="#EAF1FF", banner_border="#C5D8FF",
        plot_pos="#2F6FED", plot_neg="#E0703A",
    ),
    "dark": dict(
        name="dark",
        bg="#14171C", sidebar="#191D24", card="#1E232B", border="#2C333E", border_strong="#3B4452",
        text="#E6E9EF", muted="#9AA3B2", faint="#6F7887",
        accent="#5B8DEF", accent_hover="#6E9BF3", accent_press="#4A7BDD", accent_soft="#243352",
        on_accent="#FFFFFF",
        input="#161A20", input_disabled="#1B2027", log="#161A20", hover="#262C36",
        danger="#E5645F", danger_hover="#EE7772", success="#3CC38A", warn="#E0B050",
        warn_bg="#332A18", warn_border="#A67C2E",
        banner="#1F2C47", banner_border="#35508A",
        plot_pos="#6E9BF3", plot_neg="#F0935E",
    ),
}

_current = PALETTES["light"]


def current():
    return _current


def set_current(name):
    global _current
    _current = PALETTES.get(name, PALETTES["light"])
    return _current


def plot_colors():
    c = _current
    return dict(bg=c["card"], fg=c["text"], grid=c["border_strong"], pos=c["plot_pos"], neg=c["plot_neg"])


# ---------------------------------------------------------------- QSS 里用到的小图标
def _icon_dir():
    d = os.path.join(tempfile.gettempdir(), "ecsuite_qss_icons")
    os.makedirs(d, exist_ok=True)
    return d


def _draw(name, color, painter_fn, size=12):
    path = os.path.join(_icon_dir(), f"{name}_{color.lstrip('#')}.png")
    scale = 2                                   # 画 2 倍图，高分屏下不糊
    pm = QtGui.QPixmap(size * scale, size * scale)
    pm.fill(QtCore.Qt.transparent)
    p = QtGui.QPainter(pm)
    p.setRenderHint(QtGui.QPainter.Antialiasing)
    p.scale(scale, scale)
    pen = QtGui.QPen(QtGui.QColor(color), 1.6)
    pen.setCapStyle(QtCore.Qt.RoundCap)
    pen.setJoinStyle(QtCore.Qt.RoundJoin)
    p.setPen(pen)
    painter_fn(p, size)
    p.end()
    pm.save(path)
    return path.replace("\\", "/")


def _poly(points):
    return QtGui.QPolygonF([QtCore.QPointF(x, y) for x, y in points])


def _icons(c):
    down = lambda p, s: p.drawPolyline(_poly([(3, 4.5), (6, 7.5), (9, 4.5)]))
    up = lambda p, s: p.drawPolyline(_poly([(3, 7.5), (6, 4.5), (9, 7.5)]))
    check = lambda p, s: p.drawPolyline(_poly([(2.5, 6.2), (5, 8.6), (9.5, 3.6)]))
    return dict(
        down=_draw("down", c["muted"], down), up=_draw("up", c["muted"], up),
        check=_draw("check", c["on_accent"], check),
    )


def build_qss(c):
    i = _icons(c)
    return f"""
* {{ font-family: {UI_FONT}; font-size: 10pt; color: {c['text']}; outline: 0; }}
QWidget#Root, QWidget#PageBody, QScrollArea, QScrollArea > QWidget > QWidget {{ background: {c['bg']}; }}
QScrollArea {{ border: none; }}
QToolTip {{ background: {c['card']}; color: {c['text']}; border: 1px solid {c['border_strong']}; padding: 4px 6px; }}

/* 侧边栏 */
QFrame#Sidebar {{ background: {c['sidebar']}; border: none; border-right: 1px solid {c['border']}; }}
QLabel#AppName {{ font-size: 13pt; font-weight: 700; }}
QLabel#AppSub {{ color: {c['muted']}; font-size: 8.5pt; }}
QLabel#NavSection {{ color: {c['faint']}; font-size: 8.5pt; font-weight: 600; padding-left: 4px; }}
QLabel#Version {{ color: {c['faint']}; font-size: 8.5pt; }}
QPushButton#InstSwitch {{ background: {c['accent_soft']}; border: 1px solid {c['banner_border']}; border-radius: 7px;
    color: {c['accent']}; font-weight: 600; font-size: 9.5pt; padding: 6px 10px; text-align: left; }}
QPushButton#InstSwitch:hover {{ background: {c['hover']}; border-color: {c['accent']}; }}
QPushButton#ModeSeg {{ background: {c['card']}; border: 1px solid {c['border_strong']}; color: {c['muted']};
    font-weight: 600; font-size: 9.5pt; padding: 5px 0px; }}
QPushButton#ModeSeg[pos="left"] {{ border-top-left-radius: 7px; border-bottom-left-radius: 7px; border-right: none; }}
QPushButton#ModeSeg[pos="right"] {{ border-top-right-radius: 7px; border-bottom-right-radius: 7px; }}
QPushButton#ModeSeg:hover {{ background: {c['hover']}; }}
QPushButton#ModeSeg:checked {{ background: {c['accent']}; border-color: {c['accent']}; color: {c['on_accent']}; }}
QLabel#InstGroup {{ color: {c['text']}; font-size: 10.5pt; }}
QPushButton#InstCard {{ background: {c['bg']}; border: 2px solid {c['border']}; border-radius: 12px; padding: 12px;
    min-height: 64px; min-width: 190px; }}
QPushButton#InstCard:hover {{ background: {c['accent_soft']}; border-color: {c['accent']}; }}
QLabel#InstCardTitle {{ font-size: 15pt; font-weight: 700; color: {c['text']}; }}
QLabel#InstCardSub {{ font-size: 9pt; color: {c['muted']}; }}
QLabel#InstBadge {{ background: {c['accent_soft']}; color: {c['accent']}; border: 1px solid {c['banner_border']};
    border-radius: 6px; padding: 3px 10px; font-weight: 600; font-size: 9pt; }}

/* 页眉 */
QLabel#PageTitle {{ font-size: 16pt; font-weight: 700; }}
QLabel#PageDesc {{ color: {c['muted']}; }}
QFrame#Footer {{ background: {c['sidebar']}; border-top: 1px solid {c['border']}; }}
QLabel#Status {{ color: {c['muted']}; font-size: 9pt; }}

/* 卡片 */
QFrame#Card {{ background: {c['card']}; border: 1px solid {c['border']}; border-radius: 10px; }}
QLabel#CardTitle {{ font-size: 10.5pt; font-weight: 700; }}
QLabel#CardHint, QLabel[muted="true"] {{ color: {c['muted']}; font-size: 9pt; }}
QLabel#Formula {{ font-family: {MONO_FONT}; font-size: 10.5pt; font-weight: 600; color: {c['accent']};
                 background: {c['accent_soft']}; border-radius: 6px; padding: 8px 10px; }}
QLabel#Good {{ color: {c['success']}; }}
QLabel#Bad {{ color: {c['danger']}; }}
QFrame#Line {{ background: {c['border']}; max-height: 1px; min-height: 1px; border: none; }}

/* 提示条 */
QFrame#Banner {{ background: {c['banner']}; border: 1px solid {c['banner_border']}; border-radius: 8px; }}
QFrame#Banner QLabel {{ background: transparent; }}
QFrame#Banner[kind="success"] {{ border-color: {c['success']}; }}
QFrame#Banner[kind="error"] {{ border-color: {c['danger']}; }}
QFrame#Banner[kind="warn"] {{ background: {c['warn_bg']}; border-color: {c['warn_border']}; }}
QFrame#Banner[kind="warn"] QLabel {{ color: {c['warn']}; }}

/* 输入框 */
QLineEdit, QPlainTextEdit, QTextEdit, QComboBox, QSpinBox, QDoubleSpinBox {{
    background: {c['input']}; border: 1px solid {c['border_strong']}; border-radius: 6px;
    padding: 5px 8px; selection-background-color: {c['accent']}; selection-color: {c['on_accent']}; }}
QLineEdit, QComboBox, QSpinBox, QDoubleSpinBox {{ min-height: 20px; }}
QLineEdit:focus, QPlainTextEdit:focus, QComboBox:focus, QSpinBox:focus, QDoubleSpinBox:focus {{ border: 1px solid {c['accent']}; }}
QLineEdit:disabled, QComboBox:disabled, QSpinBox:disabled, QDoubleSpinBox:disabled {{
    background: {c['input_disabled']}; color: {c['faint']}; border-color: {c['border']}; }}
QPlainTextEdit#Log {{ background: {c['log']}; border: 1px solid {c['border']}; font-family: {MONO_FONT}; font-size: 9.5pt; }}
QPlainTextEdit#Result {{ background: {c['log']}; border: 1px solid {c['border']}; }}

QComboBox {{ padding-right: 24px; }}
QComboBox::drop-down {{ border: none; width: 24px; }}
QComboBox::down-arrow {{ image: url({i['down']}); width: 12px; height: 12px; }}
QComboBox QAbstractItemView {{ background: {c['card']}; border: 1px solid {c['border_strong']};
    selection-background-color: {c['accent_soft']}; selection-color: {c['text']}; padding: 4px; outline: 0; }}
QSpinBox::up-button, QSpinBox::down-button, QDoubleSpinBox::up-button, QDoubleSpinBox::down-button {{
    border: none; width: 20px; background: transparent; }}
QSpinBox::up-arrow, QDoubleSpinBox::up-arrow {{ image: url({i['up']}); width: 10px; height: 10px; }}
QSpinBox::down-arrow, QDoubleSpinBox::down-arrow {{ image: url({i['down']}); width: 10px; height: 10px; }}

/* 表格 */
QTableWidget, QTableView {{ background: {c['input']}; alternate-background-color: {c['log']};
    border: 1px solid {c['border']}; border-radius: 6px; gridline-color: {c['border']};
    selection-background-color: {c['accent_soft']}; selection-color: {c['text']}; }}
QHeaderView::section {{ background: {c['log']}; color: {c['muted']}; border: none;
    border-bottom: 1px solid {c['border']}; border-right: 1px solid {c['border']};
    padding: 5px 8px; font-weight: 600; font-size: 9pt; }}
QTableCornerButton::section {{ background: {c['log']}; border: none; }}

/* 标签页与列表 */
QTabWidget::pane {{ background: {c['card']}; border: 1px solid {c['border']}; border-radius: 8px; top: -1px; }}
QTabBar::tab {{ background: transparent; color: {c['muted']}; padding: 7px 16px;
    margin-right: 2px; border: 1px solid transparent; border-top-left-radius: 7px; border-top-right-radius: 7px; }}
QTabBar::tab:hover {{ background: {c['hover']}; color: {c['text']}; }}
QTabBar::tab:selected {{ background: {c['card']}; color: {c['accent']}; font-weight: 600;
    border-color: {c['border']}; border-bottom-color: {c['card']}; }}
QListWidget {{ background: {c['input']}; border: 1px solid {c['border']}; border-radius: 6px; outline: 0; }}
QListWidget::item {{ padding: 4px 6px; }}
QListWidget::item:selected {{ background: {c['accent_soft']}; color: {c['text']}; }}
QSplitter::handle {{ background: transparent; }}

/* 单选按钮 */
QRadioButton {{ spacing: 6px; background: transparent; }}
QRadioButton::indicator {{ width: 14px; height: 14px; border: 1px solid {c['border_strong']};
    border-radius: 8px; background: {c['input']}; }}
QRadioButton::indicator:hover {{ border-color: {c['accent']}; }}
QRadioButton::indicator:checked {{ width: 6px; height: 6px; border: 5px solid {c['accent']};
    border-radius: 8px; background: {c['card']}; }}

/* 按钮 */
QPushButton {{ background: {c['card']}; border: 1px solid {c['border_strong']}; border-radius: 6px;
    padding: 6px 14px; min-height: 20px; }}
QPushButton:hover {{ background: {c['hover']}; border-color: {c['accent']}; }}
QPushButton:pressed {{ background: {c['accent_soft']}; }}
QPushButton:disabled {{ color: {c['faint']}; background: {c['input_disabled']}; border-color: {c['border']}; }}
QPushButton[kind="primary"] {{ background: {c['accent']}; border: 1px solid {c['accent']};
    color: {c['on_accent']}; font-weight: 700; padding: 7px 18px; }}
QPushButton[kind="primary"]:hover {{ background: {c['accent_hover']}; border-color: {c['accent_hover']}; }}
QPushButton[kind="primary"]:pressed {{ background: {c['accent_press']}; }}
QPushButton[kind="primary"]:disabled {{ background: {c['border_strong']}; border-color: {c['border_strong']}; color: {c['card']}; }}
QPushButton[kind="accent-outline"] {{ border: 1px solid {c['accent']}; color: {c['accent']}; font-weight: 600; }}
QPushButton[kind="accent-outline"]:hover {{ background: {c['accent_soft']}; }}
QPushButton[kind="accent-outline"]:disabled {{ color: {c['faint']}; border-color: {c['border']}; }}
QPushButton[kind="danger"] {{ background: {c['danger']}; border: 1px solid {c['danger']};
    color: #FFFFFF; font-weight: 700; padding: 7px 18px; }}
QPushButton[kind="danger"]:hover {{ background: {c['danger_hover']}; border-color: {c['danger_hover']}; }}
QPushButton[kind="link"] {{ background: transparent; border: none; color: {c['accent']}; padding: 2px 4px; }}
QPushButton[kind="link"]:hover {{ text-decoration: underline; background: transparent; }}
QPushButton[kind="ghost"] {{ background: transparent; border: none; color: {c['muted']}; padding: 4px 8px; }}
QPushButton[kind="ghost"]:hover {{ background: {c['hover']}; color: {c['text']}; }}

/* 复选框 */
QCheckBox {{ spacing: 8px; background: transparent; }}
QCheckBox::indicator, QTableView::indicator {{ width: 16px; height: 16px; border: 1px solid {c['border_strong']};
    border-radius: 4px; background: {c['input']}; }}
QCheckBox::indicator:hover, QTableView::indicator:hover {{ border-color: {c['accent']}; }}
QCheckBox::indicator:checked, QTableView::indicator:checked {{ background: {c['accent']}; border-color: {c['accent']}; image: url({i['check']}); }}
QCheckBox::indicator:disabled, QTableView::indicator:disabled {{ background: {c['input_disabled']}; border-color: {c['border']}; }}
QCheckBox:disabled {{ color: {c['faint']}; }}

/* 进度条 */
QProgressBar {{ background: {c['border']}; border: none; border-radius: 4px; min-height: 8px; max-height: 8px;
    text-align: center; color: transparent; }}
QProgressBar::chunk {{ background: {c['accent']}; border-radius: 4px; }}

/* 滚动条 */
QScrollBar:vertical {{ background: transparent; width: 10px; margin: 2px; }}
QScrollBar::handle:vertical {{ background: {c['border_strong']}; border-radius: 3px; min-height: 28px; }}
QScrollBar::handle:vertical:hover {{ background: {c['faint']}; }}
QScrollBar:horizontal {{ background: transparent; height: 10px; margin: 2px; }}
QScrollBar::handle:horizontal {{ background: {c['border_strong']}; border-radius: 3px; min-width: 28px; }}
QScrollBar::add-line, QScrollBar::sub-line {{ width: 0; height: 0; }}
QScrollBar::add-page, QScrollBar::sub-page {{ background: transparent; }}

/* 对话框 */
QDialog, QMessageBox {{ background: {c['card']}; }}
QLabel {{ background: transparent; }}
"""
