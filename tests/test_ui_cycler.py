# -*- coding: utf-8 -*-
"""充放电分析页面界面测试（offscreen）：添加文件、设置联动、倍率标签、选圈、峰窗口、GITT 参数、导出、换主题。
读文件用合成数据代替（load_cell 被替换），不需要真实数据。"""
import time
import zipfile

import numpy as np
import pytest
from PyQt5 import QtCore

from ecsuite.ui.widgets import Msg
from test_cycler import Builder, add_cycle


def wait(app, cond, timeout=60):
    t0 = time.time()
    while not cond():
        app.processEvents()
        time.sleep(0.01)
        assert time.time() - t0 < timeout, "等待超时"
    for _ in range(5):
        app.processEvents()


def idle(p):
    return lambda: not p.is_running() and not p._timer.isActive() and p._pending is None


def _rate_cell(name):
    b = Builder()
    for r in (0.1, 0.2, 0.5, 0.1):
        for _ in range(3):
            add_cycle(b, 0.35 * (1 - 0.1 * r), 0.34 * (1 - 0.1 * r), rate_d=r, rate_c=r, n=200)
    return b.cell(name)


def _gitt_cell(name):
    b = Builder(mass_g=0.0015)
    b.rest(0.8, n=30, dt=60)
    E = 0.8
    for _ in range(5):
        t = np.arange(1, 61) * 10.0
        v = E - 0.01 - 0.004 * np.sqrt(t)
        b.add("discharge", v, np.linspace(0, 0.05, 60), current=0.3, dt=10.0)
        E -= 0.02
        b.add("rest", E + (v[-1] - E) * np.exp(-np.arange(1, 121) / 10), dt=30.0)
    b.add("charge", np.linspace(E, 1.0, 50), np.linspace(0, 0.2, 50), current=0.3)
    return b.cell(name)


@pytest.fixture()
def win(qapp, tmp_path, monkeypatch):
    from ecsuite.ui.main_window import MainWindow
    from ecsuite.ui.pages import cycler_page
    from ecsuite.ui.widgets import Msg

    monkeypatch.setattr(cycler_page, "load_cell",
                        lambda p: (_rate_cell if "rate" in p.stem else _gitt_cell)(p.stem))
    Msg.silent, Msg.history, Msg.ask_answer = True, [], True
    settings = QtCore.QSettings(str(tmp_path / "settings.ini"), QtCore.QSettings.IniFormat)
    w = MainWindow(settings)
    w.resize(1400, 900)
    w.show()
    yield w
    w.close()


def test_cycler_page_flow(win, qapp, tmp_path):
    win.show_page("cycler")
    p = win.cycler_page
    files = []
    for n in ("A_rate", "B_gitt"):
        f = tmp_path / f"{n}.cex"
        f.write_bytes(b"")
        files.append(f)
    (tmp_path / "notes.txt").write_text("x")
    assert p.add_paths([str(tmp_path)]) == 2                   # 文件夹：只收 .cex/.ndax/.nda
    wait(qapp, lambda: len(p.entries) == 2 and all(e["result"] for e in p.entries) and idle(p)())
    assert p.tbl_files.rowCount() == 2 and p.current == 0
    assert p.add_paths([str(files[0])]) == 0 and Msg.history     # 重复添加给提示

    r = p.entries[0]["result"]
    assert r.cell.n_cycles == 12 and r.rate.is_rate_test
    assert list(r.rate.segments["倍率"]) == ["0.1C", "0.2C", "0.5C", "0.1C"]

    # 每个标签页都能画
    for i in range(p.tabs.count()):
        p.tabs.setCurrentIndex(i)
        wait(qapp, idle(p))

    # 当前文件设置：改质量 → 只重算当前文件
    other = p.entries[1]["result"]
    p.ed_mass.setText("2")
    p.ed_mass.editingFinished.emit()
    wait(qapp, lambda: p.entries[0]["result"].settings.mass_g == pytest.approx(0.002) and idle(p)())
    assert p.entries[1]["result"] is other
    assert p.entries[0]["result"].summary["rev"].iloc[0] == pytest.approx(0.34 * 0.99 / 0.002, rel=1e-6)
    p.bt_mass_reset.click()
    wait(qapp, lambda: p.entries[0]["result"].settings.mass_g == pytest.approx(0.001) and idle(p)())

    # CE 方向手动
    p.cb_ce.setCurrentIndex(p.cb_ce.findData("charge_first"))
    wait(qapp, lambda: p.entries[0]["result"].summary.attrs["lead"] == "charge" and idle(p)())
    assert "先充电" in p.lb_ce.text()
    p.cb_ce.setCurrentIndex(0)
    wait(qapp, lambda: p.entries[0]["result"].summary.attrs["lead"] == "discharge" and idle(p)())

    # 倍率标签改名
    p.tabs.setCurrentIndex(1)
    wait(qapp, idle(p))
    p.tbl_rate.item(0, 1).setText("37 mA/g")
    wait(qapp, lambda: p.entries[0]["result"].rate.segments["倍率"].iloc[0] == "37 mA/g" and idle(p)())
    assert p.entries[0]["result"].rate.segments["倍率"].iloc[3] == "37 mA/g"
    p._reset_rate_labels()
    wait(qapp, lambda: p.entries[0]["result"].rate.segments["倍率"].iloc[0] == "0.1C" and idle(p)())

    # 选圈：快捷按钮 + 文本，两个标签页同步
    p._quick_cycles("rate_last")
    wait(qapp, idle(p))
    assert p.entries[0]["result"].cycles == [3, 6, 9, 12]
    assert p.ed_cycles2.text() == p.ed_cycles.text() == "3,6,9,12"
    p.ed_cycles.setText("1, 5-11:3, 99")
    p.ed_cycles.editingFinished.emit()
    wait(qapp, lambda: p.entries[0]["result"].cycles == [1, 5, 8, 11] and idle(p)())
    assert p.entries[0]["result"].cycle_notes

    # 峰窗口：删除一个 → 只跟踪剩下的；重新找峰恢复
    p.tabs.setCurrentIndex(4)
    wait(qapp, idle(p))
    n0 = p.tbl_peaks.rowCount()
    assert n0 >= 2
    p.tbl_peaks.setCurrentCell(0, 0)
    p._del_peak()
    wait(qapp, lambda: len(p.entries[0]["result"].peak_windows) == n0 - 1 and idle(p)())
    p._reset_peaks()
    wait(qapp, lambda: len(p.entries[0]["result"].peak_windows) == n0 and idle(p)())
    p.cb_peak_view.setCurrentIndex(1)
    wait(qapp, idle(p))

    # GITT：选第二个文件，填面积和密度后有 D
    p.tbl_files.selectRow(1)
    wait(qapp, lambda: p.current == 1)
    p.tabs.setCurrentIndex(5)
    p.ed_area.setText("1")
    p.ed_area.editingFinished.emit()
    p.ed_rho.setText("2.2")
    p.ed_rho.editingFinished.emit()
    wait(qapp, lambda: idle(p)() and p.entries[1]["result"].gitt["D (cm²/s)"].notna().all())
    assert p.tbl_gitt.rowCount() == 5
    assert p.settings.value("cycler/gitt_rho") == "2.2"

    # 不勾选的文件不导出
    p.tbl_files.item(1, 0).setCheckState(QtCore.Qt.Unchecked)
    out = tmp_path / "导出.zip"
    p.export_zip(str(out))
    wait(qapp, lambda: idle(p)() and p.last_zip)
    with zipfile.ZipFile(out) as zf:
        names = zf.namelist()
    assert any("origin/Cycler_Origin.py" in n for n in names)
    assert not any("GITT" in n for n in names)

    win.apply_theme("dark")
    wait(qapp, idle(p))
    p.clear_files()
    assert not p.entries and not p.bt_export.isEnabled()


def test_domain_switch_and_battery_chooser(qapp, tmp_path, monkeypatch):
    """两组：电化学（东华 / 辰华）和电池（蓝电 / 新威）；侧边栏只显示本组页面，重启后记住。"""
    from PyQt5 import QtWidgets

    from ecsuite.ui.instrument import InstrumentChooserDialog, needs_instrument_chooser, resolve_startup
    from ecsuite.ui.main_window import MainWindow

    monkeypatch.delenv("ECSUITE_INSTRUMENT", raising=False)
    s = QtCore.QSettings(str(tmp_path / "d.ini"), QtCore.QSettings.IniFormat)
    assert needs_instrument_chooser(s)

    class _PickNeware(InstrumentChooserDialog):
        def exec_(self):
            self.bt_neware.click()
            return QtWidgets.QDialog.Accepted

    assert resolve_startup(s, dialog_cls=_PickNeware) == ("donghua", "battery", "neware")
    assert not needs_instrument_chooser(s) and s.value("instrument") is None

    w = MainWindow(s)
    w.show()
    qapp.processEvents()
    assert w.domain == "battery" and w.current == "cycler" and w.battery_instrument == "neware"
    assert "新威" in w.bt_instrument.text() and "新威" in w.windowTitle()
    assert w.nav_box["battery"].isVisible() and not w.nav_box["ec"].isVisible()
    assert w.cycler_page.instrument == "neware"

    w.bt_instrument.click()                               # 组内切换：新威 → 蓝电
    assert w.battery_instrument == "land" and w.cycler_page.instrument == "land"
    assert w.instrument == "donghua"

    w.bt_domain["ec"].click()                             # 换组：回到电化学的默认页
    assert w.domain == "ec" and w.current == "eis" and "东华" in w.bt_instrument.text()
    assert w.nav_box["ec"].isVisible() and not w.nav_box["battery"].isVisible()
    w.bt_instrument.click()
    assert w.instrument == "chi" and w.battery_instrument == "land"
    w.show_page("drt")
    w.bt_domain["battery"].click()
    assert w.current == "cycler"
    w.bt_domain["ec"].click()
    assert w.current == "drt"                              # 每组记住上次的页面
    w.set_instrument("neware")                             # 选电池仪器时自动换到电池组
    assert w.domain == "battery" and w.current == "cycler"
    w.close()

    w2 = MainWindow(s)
    assert w2.domain == "battery" and w2.battery_instrument == "neware" and w2.instrument == "chi"
    w2.close()
