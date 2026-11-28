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
            ok = len(res["ok"]) == 7 and not res["failed"] and not missing
        lines.insert(0, f"{'SELFTEST OK' if ok else 'SELFTEST FAILED'}  ECSuite {__version__}  "
                        f"frozen={getattr(sys, 'frozen', False)}  spectra={len(res['ok'])}/7  "
                        f"files={len(names)}  missing={missing}")
        code = 0 if ok else 1
    except Exception:
        lines.insert(0, "SELFTEST FAILED\n" + traceback.format_exc())
        code = 1
    with open(report_path, "w", encoding="utf-8") as fh:
        fh.write("\n".join(str(x) for x in lines) + "\n")
    return code


def main():
    multiprocessing.freeze_support()
    if len(sys.argv) >= 3 and sys.argv[1] == "--selftest":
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

    from ecsuite.ui.main_window import MainWindow, app_icon
    app = QtWidgets.QApplication(sys.argv)
    app.setStyle("Fusion")
    app.setWindowIcon(app_icon())
    w = MainWindow()
    w.show()
    sys.exit(app.exec_())


if __name__ == "__main__":
    main()
