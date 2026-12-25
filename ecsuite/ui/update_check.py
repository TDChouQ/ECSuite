# -*- coding: utf-8 -*-
"""检查更新的界面部分：启动后和每隔一段时间在后台查一次，有新版时在窗口顶部、侧边栏和托盘提示。联网部分在 ecsuite/updates.py。"""
import threading
import time

from PyQt5 import QtCore, QtGui, QtWidgets

from .. import __version__, updates
from . import theme
from .widgets import Banner, Msg, button, muted

EVERY = 24 * 3600            # 自动检查的间隔，秒
FIRST_DELAY = 5000           # 启动后多久查第一次，毫秒，避开启动时的加载
RETRY = 3600 * 1000          # 程序一直开着时，每小时看一次到没到时间；上次没连上也在这时重试


class UpdateDialog(QtWidgets.QDialog):
    def __init__(self, release, auto, parent=None):
        super().__init__(parent)
        self.setWindowTitle("发现新版本")
        self.resize(560, 480)
        self.choice = ""
        lay = QtWidgets.QVBoxLayout(self)
        lay.setContentsMargins(20, 18, 20, 16)
        lay.setSpacing(10)
        title = QtWidgets.QLabel(f"ECSuite v{release.version}")
        title.setObjectName("AppName")
        lay.addWidget(title)
        lay.addWidget(muted(f"当前版本 v{__version__}" + (f"　·　发布于 {release.date}" if release.date else "")))
        self.notes = QtWidgets.QTextBrowser()
        self.notes.setOpenExternalLinks(True)
        self.notes.document().setMarkdown(release.notes or "没有取到更新内容，可以到下载页面看。",
                                          QtGui.QTextDocument.MarkdownFeatures(QtGui.QTextDocument.MarkdownNoHTML))
        self._restyle()
        lay.addWidget(self.notes, 1)
        lay.addWidget(muted("下载新的 ECSuite.exe 后，关掉本程序，用新文件替换旧文件即可。设置会保留。"))
        self.cb_auto = QtWidgets.QCheckBox("自动检查更新（每天最多一次）")
        self.cb_auto.setChecked(auto)
        lay.addWidget(self.cb_auto)
        row = QtWidgets.QHBoxLayout()
        row.addWidget(button("跳过这一版", "ghost", "以后不再提示这一版，有更新的版本时再提示", lambda: self._done("skip")))
        row.addStretch(1)
        row.addWidget(button("以后再说", on_click=lambda: self._done("")))
        row.addWidget(button("打开下载页面", "primary", on_click=lambda: self._done("open")))
        lay.addLayout(row)

    def _restyle(self):
        """Qt 给代码用等宽字体（中文环境下常缺字），给链接用固定的深蓝色（深色主题里看不清）；都改成和界面一致。"""
        doc = self.notes.document()
        todo = []
        block = doc.begin()
        while block.isValid():
            it = block.begin()
            while not it.atEnd():
                f = it.fragment()
                if f.charFormat().isAnchor() or f.charFormat().fontFixedPitch():
                    todo.append((f.position(), f.length(), f.charFormat()))
                it += 1
            block = block.next()
        for pos, n, fmt in todo:
            if fmt.isAnchor():
                fmt.setForeground(QtGui.QColor(theme.current()["accent"]))
            if fmt.fontFixedPitch():
                fmt.clearProperty(QtGui.QTextFormat.FontFixedPitch)
                fmt.clearProperty(QtGui.QTextFormat.FontFamily)
                fmt.clearProperty(QtGui.QTextFormat.FontFamilies)
            cur = QtGui.QTextCursor(doc)
            cur.setPosition(pos)
            cur.setPosition(pos + n, QtGui.QTextCursor.KeepAnchor)
            cur.setCharFormat(fmt)
        self.notes.moveCursor(QtGui.QTextCursor.Start)       # 从头开始看

    def _done(self, choice):
        self.choice = choice
        self.accept()


class UpdateChecker(QtCore.QObject):
    """window 需要有 settings、set_status()、_notify()。界面控件由 window 摆放：bar（窗口顶部的提示条）、bt_check（侧边栏）。"""
    _result = QtCore.pyqtSignal(object)              # Release 或 UpdateError

    def __init__(self, window, fetch=updates.fetch_latest):
        super().__init__(window)
        self.window, self.settings, self._fetch = window, window.settings, fetch
        self.release = None                          # 比当前新的版本
        self._busy = False
        self._manual = False                         # 这次查完要不要弹窗告诉用户结果
        self.banner = Banner()
        self.bar = QtWidgets.QWidget()               # 提示条外面留边距，整个一起隐藏
        lay = QtWidgets.QVBoxLayout(self.bar)
        lay.setContentsMargins(28, 12, 28, 0)
        lay.addWidget(self.banner)
        self.bar.hide()
        self.banner.closed.connect(self.bar.hide)
        self.bt_check = button("检查更新", "link", on_click=self.clicked)
        self._result.connect(self._on_result)
        self.timer = QtCore.QTimer(self)
        self.timer.setInterval(RETRY)
        self.timer.timeout.connect(self.tick)

    # ---------- 设置
    @property
    def auto(self) -> bool:
        return self.settings.value("update/auto", True, type=bool)

    def set_auto(self, on):
        self.settings.setValue("update/auto", bool(on))

    # ---------- 自动检查
    def start(self):
        """程序启动后调用一次。上次已经查到的新版不用联网，直接提示。"""
        r = updates.Release.from_json(self.settings.value("update/latest", ""))
        if self.auto and r and self._wanted(r):
            self._show(r)
        QtCore.QTimer.singleShot(FIRST_DELAY, self.tick)
        self.timer.start()

    def tick(self):
        try:
            last = float(self.settings.value("update/last_check", 0))
        except (TypeError, ValueError):
            last = 0.0
        if self.auto and not 0 <= time.time() - last < EVERY:
            self.check(manual=False)

    def _wanted(self, r) -> bool:
        return updates.is_newer(r.version, __version__) and r.version != self.settings.value("update/skip", "")

    # ---------- 联网
    def check(self, manual=True):
        if manual:                                   # 后台正在自动查时点了手动检查：等同一次的结果
            self._manual = True
            self.bt_check.setText("正在检查更新…")
        self.bt_check.setEnabled(False)
        if self._busy:
            return
        self._busy = True

        def job():
            try:
                res = self._fetch()
            except updates.UpdateError as e:
                res = e
            except Exception as e:
                res = updates.UpdateError(f"检查更新出错：{e}")
            try:
                self._result.emit(res)
            except RuntimeError:
                pass                                 # 窗口已经关了
        # 守护线程：关程序时不用等网络超时
        threading.Thread(target=job, name="update-check", daemon=True).start()

    def _on_result(self, res):
        manual, self._manual, self._busy = self._manual, False, False
        self.bt_check.setEnabled(True)
        self._sync_button()
        if isinstance(res, Exception):
            if manual:
                Msg.warn(self.window, str(res), "检查更新")
            return
        self.settings.setValue("update/last_check", time.time())
        self.settings.setValue("update/latest", res.to_json())
        if manual and not updates.is_newer(res.version, __version__):
            Msg.info(self.window, f"已经是最新版本（v{__version__}）。", "检查更新")
        elif manual or self._wanted(res):
            self._show(res)
            if manual:
                self.open_dialog()
            elif self.settings.value("update/notified", "") != res.version:      # 同一版的托盘通知只弹一次
                self.settings.setValue("update/notified", res.version)
                self.window._notify("ECSuite 有新版本", f"v{res.version} 已发布，点这里查看。", True)

    # ---------- 提示
    def _sync_button(self):
        self.bt_check.setText(f"有新版本 v{self.release.version}" if self.release else "检查更新")

    def _show(self, r):
        self.release = r
        self._sync_button()
        self.banner.show_message(f"<b>ECSuite v{r.version} 已发布</b>（当前 v{__version__}）", "info",
                                 [("查看更新内容", self.open_dialog), ("打开下载页面", self.open_page), ("跳过这一版", self.skip)])
        self.bar.show()

    def clicked(self):
        if self.release:
            self.open_dialog()
        else:
            self.check(manual=True)

    def open_dialog(self):
        if self.release is None:
            return
        d = UpdateDialog(self.release, self.auto, self.window)
        if not Msg.silent:
            d.exec_()
        self.finish_dialog(d)

    def finish_dialog(self, d):
        self.set_auto(d.cb_auto.isChecked())
        if d.choice == "open":
            self.open_page()
        elif d.choice == "skip":
            self.skip()
        d.deleteLater()

    def open_page(self):
        if self.release and not QtGui.QDesktopServices.openUrl(QtCore.QUrl(self.release.url)):
            Msg.warn(self.window, f"没能打开浏览器，请手动打开：\n{self.release.url}", "检查更新")

    def skip(self):
        if self.release:
            self.settings.setValue("update/skip", self.release.version)
        self.release = None
        self.bar.hide()
        self._sync_button()
