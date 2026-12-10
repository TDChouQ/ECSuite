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


def selftest(report_path):
    """
    自检（打包成 exe 后用来确认计算模块都带上了）：用合成数据走一遍“原位 EIS 分段 → DRT”，
    把结果写到 report_path。用法：ECSuite.exe --selftest 结果文件.txt
    """
    import os
    import tempfile
    import traceback
    import zipfile
    lines = []
    try:
        from PyQt5 import QtWidgets
        app = QtWidgets.QApplication.instance() or QtWidgets.QApplication(sys.argv[:1])   # noqa: F841
        import numpy as np
        import pandas as pd
        from ecsuite import __version__
        from ecsuite.core import pipeline, drt_core, origin_export
        from ecsuite.core.drt_options import DRTParams
        from ecsuite.core.methods import (
            CVParams, CellType, InsituParams,
            build_cv_steps, build_insitu_steps, chi_macro, donghua_xml,
        )
        import xml.etree.ElementTree as ET

        f = np.logspace(5, -1, 25)
        w = 2 * np.pi * f
        rows = []
        for k, v in enumerate([3.0, 3.0, 3.2, 3.4, 3.6, 3.4, 3.2], 1):
            z = 2.5 + (20 + 3 * k) / (1 + (1j * w * 2e-4) ** 0.85) + (40 + 5 * k) / (1 + (1j * w * 0.3) ** 0.8)
            rows.append([f"Segment{k}(控制电位EIS)", None, None, None])
            rows.append(["Freq(Hz)", "Zre(Ω)", "Zim(Ω)", "E(V)"])
            rows += [[f[i], z.real[i], z.imag[i], v] for i in range(len(f))]
        with tempfile.TemporaryDirectory(prefix="ecsuite_selftest_") as tmp:
            xlsx = os.path.join(tmp, "selftest.xlsx")
            pd.DataFrame(rows).to_excel(xlsx, header=False, index=False)
            out = os.path.join(tmp, "out.zip")
            res = pipeline.run_split_and_drt(xlsx, out, pipeline.SplitOptions(), DRTParams(),
                                             log=lines.append, drt_core=drt_core, origin=True)
            with zipfile.ZipFile(out) as zf:
                names = zf.namelist()
            need = ["03_DRT/summary/DRT_map.png", "03_DRT/summary/DRT_all.xlsx",
                    f"03_DRT/{origin_export.FOLDER}/{origin_export.SCRIPT_NAME}", "01_EIS分段/summary.csv"]
            missing = [n for n in need if not any(x.endswith(n) for x in names)]

            # A7: 自检同步验证方法生成器（CHI 宏 + 东华 XML 模板加载）
            p_is = InsituParams(
                cell_type=CellType.CATHODE, upper=4.3, lower=2.5, current=1e-4,
                charge_points=[3.5, 4.3], discharge_points=[3.5, 2.5], folder=r"C:\chi\selftest",
            )
            p_cv = CVParams(cell_type=CellType.ANODE, upper=2.0, lower=0.01, folder=r"C:\chi\selftest")
            chi_is = chi_macro.render_insitu(build_insitu_steps(p_is), p_is)
            chi_cv = chi_macro.render_cv(build_cv_steps(p_cv), p_cv)
            dh_is = donghua_xml.render_insitu_xml(build_insitu_steps(p_is), p_is)
            dh_cv = donghua_xml.render_cv_xml(build_cv_steps(p_cv), p_cv)
            ET.fromstring(dh_is)
            ET.fromstring(dh_cv)
            methods_ok = (
                chi_is.endswith("end\r\n") and chi_cv.endswith("end\r\n")
                and len(dh_is) > 1000 and len(dh_cv) > 1000
            )
            lines.append(
                f"methods={'ok' if methods_ok else 'failed'} "
                f"(chi_insitu={len(chi_is)}B, chi_cv={len(chi_cv)}B, "
                f"dh_insitu={len(dh_is)}B, dh_cv={len(dh_cv)}B)"
            )

            ok = len(res["ok"]) == 7 and not res["failed"] and not missing and methods_ok
        lines.insert(0, f"{'SELFTEST OK' if ok else 'SELFTEST FAILED'}  ECSuite {__version__}  "
                        f"frozen={getattr(sys, 'frozen', False)}  spectra={len(res['ok'])}/7  "
                        f"files={len(names)}  missing={missing}  methods={'ok' if methods_ok else 'failed'}")
        code = 0 if ok else 1
    except Exception:
        lines.insert(0, "SELFTEST FAILED\n" + traceback.format_exc())
        code = 1
    with open(report_path, "w", encoding="utf-8") as fh:
        fh.write("\n".join(str(x) for x in lines) + "\n")
    return code


def _startup_log(t0, marks):
    """设置了环境变量 ECSUITE_STARTUP_LOG 时，把启动各阶段的耗时写到该文件（检查启动速度用）。"""
    import os
    import time
    path = os.environ.get("ECSUITE_STARTUP_LOG")
    if not path:
        return
    try:
        with open(path, "w", encoding="utf-8") as fh:
            for name, t in marks:
                fh.write(f"{name}\t{t - t0:.3f}\n")
    except Exception:
        pass


def main():
    import time
    t0 = time.perf_counter()
    marks = [("python_start", t0)]
    multiprocessing.freeze_support()
    if len(sys.argv) >= 3 and sys.argv[1] == "--selftest":
        _close_bootloader_splash()
        sys.exit(selftest(sys.argv[2]))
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

    app = QtWidgets.QApplication(sys.argv)
    app.setStyle("Fusion")
    app.setQuitOnLastWindowClosed(False)            # 有托盘图标；主窗口关闭时由主窗口自己退出程序
    splash = None
    try:
        from PyQt5 import QtGui
        from ecsuite import resource_path
        app.setWindowIcon(QtGui.QIcon(resource_path("app.ico")))
        # 先显示带动画的启动画面，再关掉解压阶段的静态启动图，中间不留空白
        from ecsuite.ui.splash import SplashScreen, close_bootloader_splash
        splash = SplashScreen()
        splash.show()
        splash.pump(0.05)
        close_bootloader_splash()
        marks.append(("splash_shown", time.perf_counter()))

        splash.step("正在加载界面…")
        from ecsuite.ui.main_window import MainWindow, make_settings
        from ecsuite.ui.instrument import needs_instrument_chooser, resolve_startup_instrument
        settings = make_settings()
        if needs_instrument_chooser(settings):
            splash.step("请选择电化学工作站…")
            splash.close()
            splash = None
            inst = resolve_startup_instrument(settings)
        else:
            inst = resolve_startup_instrument(settings)
        if splash is not None:
            splash.step("正在准备窗口…")
        w = MainWindow(settings=settings, instrument=inst)
        marks.append(("window_built", time.perf_counter()))
        if splash is not None:
            splash.step("即将完成…")
            splash.finish(w)
        else:
            w.show()
            w.raise_()
            w.activateWindow()
        marks.append(("window_shown", time.perf_counter()))
    except Exception:
        import traceback
        _close_bootloader_splash()
        if splash is not None:
            splash.close()
        QtWidgets.QMessageBox.critical(None, "ECSuite 启动失败", traceback.format_exc())
        sys.exit(1)
    _startup_log(t0, marks)
    sys.exit(app.exec_())


def _close_bootloader_splash():
    try:
        import pyi_splash
        pyi_splash.close()
    except Exception:
        pass


if __name__ == "__main__":
    main()
