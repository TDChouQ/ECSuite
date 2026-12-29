# -*- coding: utf-8 -*-
"""测试公共部分：合成东华格式的 Excel、加载原版程序做对照。"""
import importlib.util
import os
import sys
import types
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

# 原版源码所在目录（含 ECTools/）。没有时跳过对照测试。
SRC = Path(os.environ.get("ECSUITE_SRC", ROOT.parent / "_src"))


def zarc(f, r0, r1, t1, r2, t2, L=0.0):
    w = 2 * np.pi * np.asarray(f)
    return r0 + r1 / (1 + (1j * w * t1) ** 0.85) + r2 / (1 + (1j * w * t2) ** 0.8) + 1j * w * L


def eis_voltages():
    """2 段 initial，6 段充电，6 段放电（其中两段电位相同，用来测重名处理）。"""
    return [3.0012, 3.0012, 3.2, 3.4, 3.6, 3.8, 4.0, 4.2, 4.0, 3.8, 3.6, 3.6, 3.4, 3.2]


def make_eis_excel(path, neg_zim_header=False, n_freq=31, with_noise_rows=True):
    f = np.logspace(5, -1, n_freq)
    rows = []
    for k, v in enumerate(eis_voltages(), 1):
        z = zarc(f, 2.5, 20 + 3 * k, 2e-4, 40 + 5 * k, 0.3)
        rows.append([f"Segment{k}(EIS(恒电位))", None, None, None, None])
        if with_noise_rows:
            rows.append(["测试参数", "幅值 5mV", None, None, None])
            rows.append([None] * 5)
        rows.append(["Freq(Hz)", "Zre(Ω)", "-Zim(Ω)" if neg_zim_header else "Zim(Ω)", "E(V)", "Time(s)"])
        for i in range(n_freq):
            zim = z.imag[i]
            rows.append([f[i], z.real[i], -zim if neg_zim_header else zim,
                         v + 1e-4 * np.sin(i), 0.5 * i])
    pd.DataFrame(rows).to_excel(path, header=False, index=False, sheet_name="EIS")
    return path


def make_cv_excel(path, n_seg=4):
    rows = []
    for k in range(1, n_seg + 1):
        rows.append([f"Segment{k}(循环伏安法(Multiple CV))", None])
        rows.append(["E(V)", "I(A)"])
        e = np.concatenate([np.linspace(2.5, 4.3, 60), np.linspace(4.3, 2.5, 60)])
        scale = np.sqrt(0.1 * k)
        cur = 1e-3 * scale * (np.exp(-((e - 3.9) / 0.12) ** 2) * (np.arange(120) < 60)
                              - 0.8 * np.exp(-((e - 3.5) / 0.12) ** 2) * (np.arange(120) >= 60)) + 1e-6 * (e - 3.4)
        rows += [[str(a), str(b)] for a, b in zip(e, cur)]
        rows.append([None, None])
    pd.DataFrame(rows).to_excel(path, header=False, index=False)
    return path


def write_spectra(folder, n=3, L=0.0):
    folder.mkdir(parents=True, exist_ok=True)
    f = np.logspace(5, -1, 41)
    for k in range(n):
        z = zarc(f, 2.5, 30 + 10 * k, 2e-4, 60 + 5 * k, 0.5, L)
        np.savetxt(folder / f"{0.1 * (k + 1):.4f}.txt", np.column_stack([f, z.real, z.imag]),
                   fmt="%.6g", delimiter="\t")
    return folder


def _stub(name, **attrs):
    m = types.ModuleType(name)
    m.__dict__.update(attrs)
    sys.modules[name] = m
    return m


@pytest.fixture(scope="session")
def old_ectools():
    """加载原版 ECTools.py（把 tkinter 换成空壳，只用其中的数据处理函数）。"""
    src = SRC / "ECTools" / "ECTools.py"
    if not src.is_file():
        pytest.skip(f"没有找到原版源码：{src}")
    saved = {k: sys.modules.get(k) for k in ("tkinter", "tkinter.ttk", "tkinter.filedialog",
                                             "tkinter.messagebox", "matplotlib.backends.backend_tkagg")}
    class _Any:
        def __init__(self, *a, **k): pass
        def __getattr__(self, n): return _Any()
        def __call__(self, *a, **k): return _Any()
    tk = _stub("tkinter", Tk=type("Tk", (), {}), BooleanVar=_Any, StringVar=_Any, IntVar=_Any,
               DoubleVar=_Any, Frame=_Any, Label=_Any, Text=_Any, PhotoImage=_Any,
               X="x", Y="y", BOTH="both", LEFT="left", RIGHT="right", END="end")
    tk.ttk = _stub("tkinter.ttk", Frame=type("Frame", (), {}), Style=_Any)
    tk.filedialog = _stub("tkinter.filedialog")
    tk.messagebox = _stub("tkinter.messagebox")
    _stub("matplotlib.backends.backend_tkagg", FigureCanvasTkAgg=_Any)
    import matplotlib
    matplotlib.use("Agg")
    rc = matplotlib.rcParams.copy()
    spec = importlib.util.spec_from_file_location("old_ectools", src)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    mod._rc_at_import = matplotlib.rcParams.copy()
    matplotlib.rcParams.update(rc)          # 原版会改全局 rcParams，这里还原
    for k, v in saved.items():
        if v is None:
            sys.modules.pop(k, None)
        else:
            sys.modules[k] = v
    return mod


@pytest.fixture(scope="session", autouse=True)
def qapp():
    """界面测试需要先有 QApplication。"""
    from PyQt5 import QtWidgets
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication(["test"])
    yield app


@pytest.fixture(autouse=True)
def _destroy_windows(qapp):
    """每个测试结束后销毁它开的窗口。

    只 close() 不销毁时，旧窗口会越积越多：每开一个新窗口都要给所有旧窗口重新套样式，越跑越慢，最后 Qt 可能崩溃。
    """
    yield
    from PyQt5 import QtCore
    windows = [w for w in qapp.topLevelWidgets() if w.parent() is None]
    if not windows:
        return
    qapp.processEvents()                                   # 先让排队的重画跑完
    for w in windows:
        for t in w.findChildren(QtCore.QThread):
            t.wait(30000)
        w.hide()
        w.deleteLater()
    qapp.sendPostedEvents(None, QtCore.QEvent.DeferredDelete)
    qapp.processEvents()
