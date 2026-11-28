# -*- coding: utf-8 -*-
"""后台线程：所有耗时操作都放在这里跑，界面不会卡住。"""
import traceback

from PyQt5 import QtCore


class FuncWorker(QtCore.QThread):
    """
    在线程里执行 fn(log=, progress=, should_stop=)，把日志 / 进度 / 结果用信号送回界面。
    fn 抛出的异常：message 送到 error 信号，完整堆栈写进日志。
    """
    log = QtCore.pyqtSignal(str)
    progress = QtCore.pyqtSignal(int, int)
    done = QtCore.pyqtSignal(object)
    error = QtCore.pyqtSignal(str)

    def __init__(self, fn, parent=None, quiet_errors=()):
        super().__init__(parent)
        self._fn = fn
        self._stop = False
        self._quiet = tuple(quiet_errors)       # 这些异常只提示消息，不打印堆栈

    def stop(self):
        self._stop = True

    def run(self):
        try:
            res = self._fn(log=lambda *a: self.log.emit(" ".join(str(x) for x in a)),
                           progress=lambda d, t: self.progress.emit(int(d), int(t)),
                           should_stop=lambda: self._stop)
            self.done.emit(res)
        except Exception as e:
            if not isinstance(e, self._quiet):
                self.log.emit(traceback.format_exc())
            self.error.emit(str(e) or type(e).__name__)


class DrtLoader(QtCore.QThread):
    """启动后在后台导入 scipy / sklearn / cvxopt / pyDRTtools，避免窗口打开前长时间白屏。"""
    loaded = QtCore.pyqtSignal(object)
    failed = QtCore.pyqtSignal(str)

    def run(self):
        try:
            from ..core import drt_core
            self.loaded.emit(drt_core)
        except Exception:
            self.failed.emit(traceback.format_exc())
