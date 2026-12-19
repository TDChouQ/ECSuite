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


def _two_files(win, qapp, tmp_path):
    win.show_page("cycler")
    p = win.cycler_page
    files = []
    for n in ("A_rate", "B_rate"):
        f = tmp_path / f"{n}.cex"
        f.write_bytes(b"")
        files.append(str(f))
    assert p.add_paths(files) == 2
    wait(qapp, lambda: len(p.entries) == 2 and all(e["result"] for e in p.entries) and idle(p)())
    assert p.current == 0
    return p


def test_edit_then_switch_file_still_recalculates_edited_file(win, qapp, tmp_path):
    """改完当前文件的设置、防抖还没到时就切到另一个文件：重算的仍是被改的那个文件。"""
    p = _two_files(win, qapp, tmp_path)
    other = p.entries[1]["result"]
    p.ed_mass.setText("2")
    p.ed_mass.editingFinished.emit()
    p.tbl_files.selectRow(1)                                   # 300 ms 防抖之内
    wait(qapp, lambda: p.current == 1 and idle(p)())
    assert p.entries[0]["settings"].mass_g == pytest.approx(0.002)
    assert p.entries[0]["result"].settings.mass_g == pytest.approx(0.002)
    assert p.entries[0]["result"].summary["rev"].iloc[0] == pytest.approx(0.34 * 0.99 / 0.002, rel=1e-6)
    assert p.entries[1]["result"] is other                     # 另一个文件没被重算

    # 两个文件先后各改一次：两个都要重算
    p.ed_mass.setText("4")
    p.ed_mass.editingFinished.emit()
    p.tbl_files.selectRow(0)
    wait(qapp, lambda: p.current == 0)
    p.ed_mass.setText("5")
    p.ed_mass.editingFinished.emit()
    wait(qapp, idle(p))
    assert [e["result"].settings.mass_g for e in p.entries] == pytest.approx([0.005, 0.004])


def test_export_waits_for_pending_recalculation(win, qapp, tmp_path, monkeypatch):
    """改完设置马上导出：导出的是按新设置算出来的结果。"""
    import io

    import pandas as pd
    from PyQt5 import QtWidgets

    def exported(path):
        with zipfile.ZipFile(path) as zf:
            name = [n for n in zf.namelist() if n.endswith(".txt") and "循环汇总_1_" in n][0]
            df = pd.read_csv(io.BytesIO(zf.read(name)), sep="\t")
            txt = zf.read([n for n in zf.namelist() if n.endswith("设置.txt")][0]).decode("utf-8-sig")
        col = [c for c in df.columns if c.startswith("充电比容量")][0]
        return df[col].iloc[0], [ln for ln in txt.splitlines() if "活性物质质量" in ln][0]

    p = _two_files(win, qapp, tmp_path)
    out = tmp_path / "立刻导出.zip"
    p.ed_mass.setText("2")
    p.ed_mass.editingFinished.emit()
    p.export_zip(str(out))                                     # 还在防抖里
    wait(qapp, lambda: idle(p)() and p.last_zip == str(out))
    cap, line = exported(out)
    assert cap == pytest.approx(0.34 * 0.99 / 0.002, rel=1e-4) and "2" in line and p._export_after is None

    # 保存对话框开着的时候后台重算：结果在选好路径之后再取
    out2 = tmp_path / "对话框.zip"

    def fake_dialog(*a, **k):
        t0 = time.time()
        while time.time() - t0 < 1.0:                          # 对话框有自己的事件循环
            qapp.processEvents()
            time.sleep(0.01)
        return str(out2), "ZIP (*.zip)"

    monkeypatch.setattr(QtWidgets.QFileDialog, "getSaveFileName", staticmethod(fake_dialog))
    p.ed_mass.setText("4")
    p.ed_mass.editingFinished.emit()
    p.export_zip()
    wait(qapp, lambda: idle(p)() and p.last_zip == str(out2))
    cap, line = exported(out2)
    assert cap == pytest.approx(0.34 * 0.99 / 0.004, rel=1e-4) and "4" in line


def test_export_reports_checked_files_without_result(win, qapp, tmp_path, monkeypatch):
    """勾选了但没有结果的文件：导出时说明，不悄悄跳过；重算出错时不拿旧结果导出。"""
    from ecsuite.ui.pages import cycler_page

    p = _two_files(win, qapp, tmp_path)
    p.entries[1]["result"] = None                              # 例如这个文件计算出错
    out = tmp_path / "少一个.zip"
    p.export_zip(str(out))
    wait(qapp, lambda: idle(p)() and p.last_zip == str(out))
    assert p._export_skipped == ["B_rate"]
    assert p.banner.property("kind") == "warn" and "B_rate" in p.banner.label.text()
    with zipfile.ZipFile(out) as zf:
        assert not any("B_rate" in n for n in zf.namelist()) and any("A_rate" in n for n in zf.namelist())

    p.entries[0]["result"] = None                              # 一个结果都没有：提示并且不导出
    Msg.history.clear()
    p.export_zip(str(tmp_path / "空.zip"))
    wait(qapp, idle(p))
    assert Msg.history and not (tmp_path / "空.zip").exists()

    # 重算出错：等着导出的那一次取消
    p.schedule("all")
    wait(qapp, lambda: idle(p)() and all(e["result"] for e in p.entries))
    old = p.entries[0]["result"]

    def boom(*a, **k):
        raise ValueError("模拟计算出错")

    monkeypatch.setattr(cycler_page, "analyze", boom)
    p.ed_mass.setText("3")
    p.ed_mass.editingFinished.emit()
    bad = tmp_path / "不该有.zip"
    p.export_zip(str(bad))
    wait(qapp, idle(p))
    assert p._export_after is None and not bad.exists() and p.last_zip == str(out)
    assert p.entries[0]["result"] is old and p.banner.property("kind") == "error"


def test_settings_fields_and_gitt_length_display(win, qapp, tmp_path):
    """没改过的设置框不回写质量；偶数平滑窗口、拟合窗口上限在控件上改成实际用的值；GITT 页显示当前的扩散长度。"""
    win.show_page("cycler")
    p = win.cycler_page
    files = []
    for n in ("A_rate", "B_gitt"):
        f = tmp_path / f"{n}.cex"
        f.write_bytes(b"")
        files.append(str(f))
    assert p.add_paths(files) == 2
    wait(qapp, lambda: len(p.entries) == 2 and all(e["result"] for e in p.entries) and idle(p)())

    # 文件里的质量有 9 位有效数字，文本框只显示 6 位
    e = p.entries[0]
    exact = 1.21759996e-3
    e["cell"].mass_g, e["cell"].mass_source, e["settings"].mass_g = exact, "file", exact
    p._select(0)
    assert p.ed_mass.text() == "1.2176"
    p.ed_area.setText("1.13")                                  # 改的是面积
    p.ed_area.editingFinished.emit()
    p.ed_mass.editingFinished.emit()                           # 质量框只是失去焦点
    wait(qapp, idle(p))
    assert e["settings"].mass_g == exact and e["settings"].area_cm2 == pytest.approx(1.13)
    p.ed_mass.setText("2")
    p.ed_mass.editingFinished.emit()
    wait(qapp, idle(p))
    assert e["settings"].mass_g == pytest.approx(0.002)
    p.bt_mass_reset.click()                                    # “用文件里的”：回到文件里的原值
    wait(qapp, idle(p))
    assert e["settings"].mass_g == exact and e["result"].settings.mass_g == exact

    # 平滑窗口填偶数：框里显示实际用的奇数
    p.sp_win.setValue(8)
    wait(qapp, idle(p))
    assert p.sp_win.value() == 9 and p.opts.dqdv.smooth_window == 9 and p.settings.value("cycler/smooth") == 9
    # 拟合窗口上限小于下限：框里显示实际用的上限
    p.sp_flo.setValue(0.6)
    p.sp_fhi.setValue(0.3)
    wait(qapp, idle(p))
    assert p.sp_fhi.value() == pytest.approx(0.65) and p.opts.gitt.fit_hi == pytest.approx(0.65)

    # GITT 页：参数不够时说缺什么，够了以后显示 L 的数值，并提醒参数对所有文件通用
    p.tbl_files.selectRow(1)
    wait(qapp, lambda: p.current == 1)
    p.tabs.setCurrentIndex(5)
    wait(qapp, idle(p))
    assert "还不能算扩散系数" in p.lb_gitt_L.text() and "对所有文件通用" in p.lb_gitt_L.text()
    p.ed_area.setText("1")
    p.ed_area.editingFinished.emit()
    p.ed_rho.setText("2.2")
    p.ed_rho.editingFinished.emit()
    wait(qapp, lambda: idle(p)() and p.entries[1]["result"].gitt["D (cm²/s)"].notna().all())
    L_um = 0.0015 / 2.2 / 1.0 * 1e4
    assert f"L = {L_um:.4g} µm" in p.lb_gitt_L.text() and "ρ = 2.2 g/cm³" in p.lb_gitt_L.text()
    assert f"{L_um:.4g} µm" in p.entries[1]["result"].gitt_note
    p.tbl_files.selectRow(0)                                   # 没有 GITT 的文件：这一行为空
    wait(qapp, lambda: p.current == 0 and idle(p)())
    assert p.lb_gitt_L.text() == ""


def test_battery_sidebar_lists_cycler_views(win, qapp):
    """电池组的侧边栏：方法生成器 + 充放电分析的每个视图各一项；充放电页不再显示标签栏。"""
    from ecsuite.ui.pages.cycler_page import TABS, VIEW_KEYS

    win.set_domain("battery")
    p = win.cycler_page
    assert not p.tabs.tabBar().isVisible()
    keys = ["bmethod"] + [f"cycler/{k}" for k in VIEW_KEYS]
    assert all(k in win.nav for k in keys) and "cycler" not in win.nav
    assert [win.nav[f"cycler/{k}"].text() for k in VIEW_KEYS] == list(TABS)
    win.nav["cycler/gitt"].click()
    assert win.current == "cycler" and p.view() == "gitt" and p.tabs.currentIndex() == TABS.index("GITT")
    assert p.lb_title.text() == "充放电分析 · GITT" and win.settings.value("ui/cycler_view") == "gitt"
    p.tabs.setCurrentIndex(1)                          # 程序里切视图时侧边栏跟着变
    assert win.nav["cycler/rate"].isChecked()
    win.nav["bmethod"].click()
    assert win.current == "bmethod" and win.stack.currentWidget() is win.bmethod_page
    win.show_page("cycler")                            # 回到充放电页时停在上次的视图
    assert p.view() == "rate" and win.nav["cycler/rate"].isChecked()
    win.show_page("cycler/dqdv")
    assert p.view() == "dqdv" and win.settings.value("ui/page_battery") == "cycler"


def test_battery_method_page_generates_both_instruments(win, qapp, tmp_path):
    """电池的方法生成器：新威要质量和比容量，生成 .xml；蓝电生成 .json，不支持 GITT。"""
    import json
    import xml.etree.ElementTree as ET

    from ecsuite.ui.widgets import Msg

    Msg.silent = True
    win.set_instrument("neware")
    page = win.bmethod_page
    win.show_page("bmethod")
    assert page.instrument == "neware" and "新威" in page.lb_output.text()
    page.set_program("rate")
    page.ed_mass.setText("")
    page.ed_cap.setText("")
    assert not page.check_and_preview() and not page.bt_save.isEnabled()      # 缺质量
    page.ed_mass.setText("1.2")
    page.ed_cap.setText("372")
    page.ed_name.setText("G-01")
    page.ed_rates.setText("0.1，0.5, 1C")
    page.sp_per_rate.setValue(3)
    assert page.check_and_preview() and page.bt_save.isEnabled()
    assert page.tbl.rowCount() == 1 + 4 * 5 + 1                               # 静置 + 4 段 × 5 步 + 结束
    assert page.tbl.item(1, 2).text() == "0.1C（0.045 mA）" and "共做 3 遍" in page.tbl.item(5, 4).text()
    assert page.default_name() == "G-01_倍率.xml"
    out = page.save_to_file(tmp_path / page.default_name())
    root = ET.fromstring(out.read_bytes().decode("gb2312").split("?>", 1)[1])
    assert root.find("config/Head_Info/PN").get("Value") == "G-01"
    assert root.find("config/Step_Info").get("Num") == "22"
    page.sp_cyc_n.setValue(50)                                                # 改参数后要重新预览
    assert page._program is None and not page.bt_save.isEnabled()

    page.set_program("gitt")
    assert page.check_and_preview() and "跳到第" in page.tbl.item(6, 4).text()
    win.set_instrument("land")                                                # 蓝电：GITT 不可选
    assert page.instrument == "land" and not page.rb_prog["gitt"].isEnabled() and page.program() == "cycle"
    page.ed_mass.setText("")
    assert page.check_and_preview()                                           # 蓝电不需要质量
    out = page.save_to_file(tmp_path / page.default_name())
    assert out.suffix == ".json"
    d = json.loads(out.read_text(encoding="utf-8"))
    assert d["GeneralAttribute"]["SpiName"] == "G-01" and [s["StepMode"] for s in d["RealStep"]][:3] == [112, 117, 112]


def test_battery_method_page_split_rates(win, qapp):
    """充、放电不同倍率：默认关；打开后两边分开填，GITT 不显示，重启后记住。"""
    from ecsuite.ui.pages.battery_method_page import BatteryMethodPage
    from ecsuite.ui.widgets import Msg

    Msg.silent = True
    win.set_instrument("land")
    page = win.bmethod_page
    win.show_page("bmethod")
    page.set_program("cycle")
    assert not page.chk_split.isChecked() and not page.params().split_rates
    assert not page.sp_cyc_rate_chg.isVisible() and page.sp_cyc_rate.isVisible()
    page.sp_cyc_rate.setValue(1.0)
    page.chk_split.setChecked(True)
    assert page.sp_cyc_rate_chg.isVisible() and page.sp_cyc_rate_chg.value() == 1.0    # 从一样的倍率开始改
    page.sp_cyc_rate_chg.setValue(0.2)
    assert page.check_and_preview()
    assert "循环 充 0.2C / 放 1C × 100 圈" in page.lb_summary.text()
    assert [page.tbl.item(r, 2).text() for r in (6, 8)] == ["1C", "0.2C"]

    page.set_program("rate")
    assert page.ed_rates_chg.isVisible() and page.lb_rates.text() == "放电倍率 (C)"
    page.ed_rates.setText("0.2, 1, 5")
    page.ed_rates_chg.setText("0.2")
    assert page.check_and_preview() and "充 0.2C / 放 5C" in page.lb_summary.text()
    page.ed_rates_chg.setText("0.2, 0.5")
    assert not page.check_and_preview() and "个数要一样" in Msg.history[-1][2]

    again = BatteryMethodPage(win.settings, "land")                                     # 重启后记住
    assert again.chk_split.isChecked() and again.ed_rates_chg.text() == "0.2, 0.5"
    win.set_instrument("neware")
    page.set_program("gitt")
    assert not page.chk_split.isVisible() and not page.params().split_rates
    page.set_program("cycle")
    page.chk_split.setChecked(False)
    assert not page.sp_cyc_rate_chg.isVisible() and not page.params().split_rates
