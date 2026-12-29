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
    自检（打包成 exe 后用来确认计算模块都带上了）：用合成数据走一遍“原位 EIS 分段 → DRT”、
    方法生成器、“EIS 拟合”和“充放电分析”，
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
        import json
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
            # 电池测试程序：新威 .xml（GB2312）和蓝电 .json
            from ecsuite.core.methods.battery import BatteryParams, generate as gen_battery
            nw = gen_battery(BatteryParams(program="gitt", mass_mg=1.2, spec_cap=372), "neware").data
            ld = gen_battery(BatteryParams(program="rate"), "land").data
            ET.fromstring(nw.decode("gb2312").split("?>", 1)[1])
            json.loads(ld.decode("utf-8"))
            methods_ok = (
                chi_is.endswith("end\r\n") and chi_cv.endswith("end\r\n")
                and len(dh_is) > 1000 and len(dh_cv) > 1000 and len(nw) > 1000 and len(ld) > 1000
            )
            lines.append(
                f"methods={'ok' if methods_ok else 'failed'} "
                f"(chi_insitu={len(chi_is)}B, chi_cv={len(chi_cv)}B, "
                f"dh_insitu={len(dh_is)}B, dh_cv={len(dh_cv)}B, neware={len(nw)}B, land={len(ld)}B)"
            )

            fit_ok = _selftest_fit(tmp, lines)
            cycler_ok = _selftest_cycler(tmp, lines)
            cvmap_ok = _selftest_cvmap(tmp, lines)
            paper_ok = _selftest_paper(tmp, lines)

            from urllib.request import HTTPSHandler      # 检查更新要用；打包漏了 ssl 时这里会失败（不联网）
            https_ok = bool(HTTPSHandler())
            ok = (https_ok and len(res["ok"]) == 7 and not res["failed"] and not missing and methods_ok and fit_ok
                  and cycler_ok and cvmap_ok and paper_ok)
        lines.insert(0, f"{'SELFTEST OK' if ok else 'SELFTEST FAILED'}  ECSuite {__version__}  "
                        f"frozen={getattr(sys, 'frozen', False)}  spectra={len(res['ok'])}/7  "
                        f"files={len(names)}  missing={missing}  methods={'ok' if methods_ok else 'failed'}  "
                        f"fit={'ok' if fit_ok else 'failed'}  cycler={'ok' if cycler_ok else 'failed'}  "
                        f"cvmap={'ok' if cvmap_ok else 'failed'}  paper={'ok' if paper_ok else 'failed'}  https={'ok' if https_ok else 'failed'}")
        code = 0 if ok else 1
    except Exception:
        lines.insert(0, "SELFTEST FAILED\n" + traceback.format_exc())
        code = 1
    with open(report_path, "w", encoding="utf-8") as fh:
        fh.write("\n".join(str(x) for x in lines) + "\n")
    return code


def _selftest_fit(tmp, lines):
    """自检“EIS 拟合”：合成双弧 + 有限扩散谱（0.5% 噪声），用 double_wo 拟合并导出 ZIP。"""
    import os
    import zipfile
    import numpy as np
    from ecsuite.core.eisfit import Spectrum, parse_cdc, fit_spectrum
    from ecsuite.core.eisfit.export import export_results

    truth = {"R1": 2.5, "CPE1-T": 2e-5, "CPE1-P": 0.88, "R2": 12.0, "CPE2-T": 5e-4, "CPE2-P": 0.85,
             "R3": 40.0, "Wo1-R": 30.0, "Wo1-T": 8.0, "Wo1-P": 0.5}
    circ = parse_cdc("R(QR)(Q(RWo))")
    f = np.logspace(5, -2, 61)
    z = circ.impedance(f, truth)
    rng = np.random.default_rng(20261211)
    z = z + 0.005 * np.abs(z) * (rng.standard_normal(f.size) + 1j * rng.standard_normal(f.size)) / np.sqrt(2)
    spec = Spectrum("selftest_fit", f, z, index=1, group="charge", voltage=0.5)
    res = fit_spectrum(spec, "double_wo")
    dev = {k: abs(res.params[k] - truth[k]) / truth[k] for k in ("R1", "R2", "R3")}
    out = os.path.join(tmp, "fit.zip")
    export_results([spec], [res], out, origin=True, log=lambda *a: None, source_name="selftest")
    with zipfile.ZipFile(out) as zf:
        names = zf.namelist()
    need = ["参数汇总.xlsx", "origin/EIS_Fit_Origin.py"]
    missing = [n for n in need if not any(x.endswith(n) for x in names)]
    ok = res.status != "失败" and max(dev.values()) < 0.03 and not missing
    # KK 检验、和 DRT 对照、活化能
    from ecsuite.core import arrhenius, eis_check, eis_crosscheck
    kk = eis_check.check_spectra([spec])
    cmp = eis_crosscheck.compare_with_drt([spec], [res])
    files = eis_crosscheck.write_check(os.path.join(tmp, "check"), [spec], kk, cmp)
    t = np.array([5.0, 25.0, 45.0])
    q = arrhenius.fit_arrhenius(t, np.exp(50e3 / arrhenius.GAS / (t + 273.15) - 15))
    files += arrhenius.export(os.path.join(tmp, "ea.xlsx"), [q])
    check_ok = (isinstance(kk[0], eis_check.KKResult) and len(cmp.tables.get(0, [])) == 2 and abs(q.ea - 50) < 1e-6
                and len(files) >= 4 and all(os.path.getsize(p) > 0 for p in files))
    lines.append(f"check={'ok' if check_ok else 'failed'} (kk={kk[0].level}, files={len(files)})")
    ok = ok and check_ok
    lines.append(f"fit={'ok' if ok else 'failed'} (status={res.status}, rms={res.rms_pct:.2f}%, "
                 + ", ".join(f"{k} 偏差 {v * 100:.2f}%" for k, v in dev.items())
                 + f", files={len(names)}, missing={missing})")
    return ok


def _selftest_cycler(tmp, lines):
    """自检“充放电分析”：新威读取库能导入；合成 3 圈数据（先放电）算汇总、dQ/dV、峰位，并导出 ZIP（含 Origin 脚本）。"""
    import os
    import zipfile
    import numpy as np
    try:
        import NewareNDA  # noqa: F401  新威 .ndax / .nda 读取
        from ecsuite.core.cycler import CellData, StepInfo
        from ecsuite.core.cycler.analysis import CellSettings
        from ecsuite.core.cycler.export import export_cycler
        from ecsuite.core.cycler.project import AnalysisOptions, analyze

        cols = {k: [] for k in ("t", "v", "i", "q", "step")}
        steps = []
        v_d = np.linspace(1.0, 0.01, 400)
        q_d = 0.35 * (0.4 / (1 + np.exp((v_d - 0.20) / 0.01)) + 0.6 / (1 + np.exp((v_d - 0.10) / 0.008)))
        q_d -= q_d[0]
        plan = []
        for _ in range(3):
            plan += [("discharge", v_d, q_d, -0.4), ("charge", v_d[::-1], q_d[-1] - q_d[::-1], 0.4)]
        for k, (kind, v, q, cur) in enumerate(plan):
            first = len(cols["t"])
            t0 = cols["t"][-1] if cols["t"] else 0.0
            cols["t"] += list(t0 + 10.0 * np.arange(1, len(v) + 1))
            cols["v"] += list(v); cols["i"] += [cur] * len(v); cols["q"] += list(q); cols["step"] += [k] * len(v)
            steps.append(StepInfo(k, kind, kind, first_row=first, last_row=len(cols["t"]) - 1, set_rate_C=0.1))
        t = np.array(cols["t"])
        st = np.concatenate([10.0 * np.arange(1, len(p[1]) + 1) for p in plan])
        q = np.array(cols["q"])
        cell = CellData("selftest_cycler", "selftest.cex", "land", t, st, np.array(cols["v"]), np.array(cols["i"]),
                        q, q * 0.15, np.array(cols["step"], np.int64), steps, mass_g=0.001, nominal_mAh_g=372)
        res = analyze(cell, CellSettings.from_cell(cell), AnalysisOptions(cycles_text="1,2,3"))
        ce = float(res.summary["ce"].iloc[1])
        n_peaks = len(res.peak_windows)
        out = os.path.join(tmp, "cycler.zip")
        export_cycler([res], out, AnalysisOptions(), origin=True, log=lambda *a: None, title="selftest")
        with zipfile.ZipFile(out) as zf:
            names = zf.namelist()
        need = ["循环汇总.xlsx", "dQdV.xlsx", "origin/Cycler_Origin.py"]
        missing = [n for n in need if not any(x.endswith(n) for x in names)]
        ok = cell.n_cycles == 3 and abs(ce - 100) < 1e-6 and n_peaks >= 4 and not missing
        lines.append(f"cycler={'ok' if ok else 'failed'} (cycles={cell.n_cycles}, ce2={ce:.3f}%, "
                     f"peaks={n_peaks}, files={len(names)}, missing={missing})")
        return ok
    except Exception:
        import traceback
        lines.append("cycler=failed\n" + traceback.format_exc())
        return False


def _selftest_cvmap(tmp, lines):
    """自检“选圈与热图”：合成 3 个扫速、每个 2 圈的 CV，选最后一圈并导出 ZIP（含 Origin 脚本）。"""
    import os
    import traceback
    import zipfile
    import numpy as np
    try:
        from ecsuite.core import cv_map
        up = np.linspace(2.5, 4.2, 200)
        e = np.r_[up, up[::-1][1:]]
        loops = []
        for seg in range(1, 7):
            s = np.sqrt((seg + 1) // 2)
            i = 1e-3 * s * np.where(np.arange(e.size) < up.size, np.exp(-((e - 3.5) / 0.1) ** 2),
                                    -np.exp(-((e - 3.35) / 0.1) ** 2))
            loops.append(cv_map.Loop(seg, "selftest.txt", e, i))
        cv_map.assign_rates(loops, [0.1, 0.2, 0.3], 2)
        cv_map.pick(loops, "last")
        res = cv_map.export_cv_map(loops, tmp, "selftest", log=lambda *a: None)
        with zipfile.ZipFile(res["zip_path"]) as zf:
            names = zf.namelist()
        missing = [n for n in ("CV_map.xlsx", "CV_map.png", "origin/CV_Origin.py") if n not in names]
        from ecsuite.core import cv_kinetics
        kin = cv_kinetics.export_kinetics(loops, tmp, "selftest", log=lambda *a: None)
        with zipfile.ZipFile(kin["zip_path"]) as zf:
            knames = zf.namelist()
        missing += [n for n in ("CV_kinetics.xlsx", "CV_kinetics.png", f"origin/{cv_kinetics.SCRIPT_NAME}") if n not in knames]
        b = kin["result"].b_raw["anodic"]
        ok = res["segs"] == [2, 4, 6] and not missing and b is not None and abs(b.b - 0.5) < 0.01
        lines.append(f"cvmap={'ok' if ok else 'failed'} (segs={res['segs']}, files={len(names)}, missing={missing})")
        return ok
    except Exception:
        lines.append("cvmap=failed\n" + traceback.format_exc())
        return False


def _selftest_paper(tmp, lines):
    """自检论文图、方法说明和工程文件：PDF / SVG 模块是用到时才加载的，打包漏了只有真的存一次才知道。"""
    import os
    import traceback
    try:
        from matplotlib.figure import Figure
        from matplotlib.backends.backend_agg import FigureCanvasAgg
        from ecsuite.core import describe, figio, project_file
        from ecsuite.core.drt_options import DRTParams
        fig = Figure()
        FigureCanvasAgg(fig)
        ax = fig.add_subplot(111)
        ax.plot([0, 1], [0, 1], label="样品")
        ax.set_xlabel("比容量 (mAh g$^{-1}$)")
        ax.legend()
        sizes = [os.path.getsize(figio.save_paper(fig, os.path.join(tmp, f"paper.{e}"))) for e in ("pdf", "svg", "png", "tif")]
        text = describe.drt(DRTParams(), "0", 1, (0.1, 1e5))
        p = os.path.join(tmp, "a" + project_file.EXT)
        project_file.save_project(p, project_file.build_project(
            p, domain="ec", instrument="donghua", battery_instrument="land", page="cv", cycler_view="cycling", files={}, pages={}))
        ok = min(sizes) > 1000 and "【English】" in text and project_file.load_project(p)["page"] == "cv"
        lines.append(f"paper={'ok' if ok else 'failed'} (sizes={sizes})")
        return ok
    except Exception:
        lines.append("paper=failed\n" + traceback.format_exc())
        return False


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
        from PyQt5 import QtCore
        from ecsuite.core.project_file import EXT as PROJECT_EXT
        from ecsuite.ui.main_window import MainWindow, make_settings
        from ecsuite.ui.instrument import needs_instrument_chooser, resolve_startup
        proj_arg = next((a for a in sys.argv[1:] if not a.startswith("-") and a.lower().endswith(PROJECT_EXT)), None)
        settings = make_settings()
        if proj_arg:
            inst, domain, battery = None, None, None
        else:
            if needs_instrument_chooser(settings):
                splash.step("请选择仪器…")
                splash.close()
                splash = None
            inst, domain, battery = resolve_startup(settings)
        if splash is not None:
            splash.step("正在准备窗口…")
        w = MainWindow(settings=settings, instrument=inst, domain=domain, battery=battery)
        marks.append(("window_built", time.perf_counter()))
        if splash is not None:
            splash.step("即将完成…")
            splash.finish(w)
        else:
            w.show()
            w.raise_()
            w.activateWindow()
        marks.append(("window_shown", time.perf_counter()))
        if proj_arg:
            QtCore.QTimer.singleShot(0, lambda p=proj_arg: w.project.open_file(p))
        w.updater.start()                           # 稍后在后台检查更新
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
