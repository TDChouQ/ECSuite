# -*- coding: utf-8 -*-
"""ECSuite 电化学数据处理工具箱 —— 程序入口。"""
import io
import multiprocessing
import sys

# 打包成无控制台的 exe 时 sys.stdout / sys.stderr 是 None，
# pyDRTtools 和其他库里的 print / write 可能因此报错，先换成空输出。
if sys.stdout is None:
    sys.stdout = io.StringIO()
if sys.stderr is None:
    sys.stderr = io.StringIO()


def main():
    multiprocessing.freeze_support()
    try:
        if hasattr(sys.stdout, "reconfigure"):
            sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass

    from PyQt5 import QtWidgets
    from PyQt5.QtCore import Qt
    if hasattr(Qt, "AA_EnableHighDpiScaling"):
        QtWidgets.QApplication.setAttribute(Qt.AA_EnableHighDpiScaling, True)
        QtWidgets.QApplication.setAttribute(Qt.AA_UseHighDpiPixmaps, True)
    if sys.platform.startswith("win"):
        try:  # 让任务栏显示本程序的图标，而不是 python 的图标
            import ctypes
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("ECSuite.App")
        except Exception:
            pass

    from ecsuite.ui.main_window import MainWindow, app_icon
    app = QtWidgets.QApplication(sys.argv)
    app.setStyle("Fusion")
    app.setWindowIcon(app_icon())
    w = MainWindow()
    w.show()
    sys.exit(app.exec_())


if __name__ == "__main__":
    main()
