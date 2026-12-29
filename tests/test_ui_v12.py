# -*- coding: utf-8 -*-
"""Task B 界面自动测试（离屏）：仪器选择与切换、CV/EIS 东华与辰华导入、方法生成器、--selftest。"""
import os
import subprocess
import sys
import time
import zipfile
from pathlib import Path

import numpy as np
import pytest
from PyQt5 import QtCore, QtWidgets

from conftest import zarc
from ecsuite.core.methods import (
    CVParams,
    CellType,
    InsituParams,
    build_cv_steps,
    build_insitu_steps,
    chi_macro,
    donghua_xml,
)


def wait(app, cond, timeout=180):
    t0 = time.time()
    while not cond():
        app.processEvents()
        time.sleep(0.01)
        assert time.time() - t0 < timeout, "等待超时"
    app.processEvents()


def idle(page):
    return lambda: not (page.worker and page.worker.isRunning())


@pytest.fixture()
def win(qapp, tmp_path, monkeypatch):
    from ecsuite.ui.main_window import MainWindow
    from ecsuite.ui.widgets import Msg
    monkeypatch.delenv("ECSUITE_INSTRUMENT", raising=False)
    Msg.silent, Msg.history, Msg.ask_answer = True, [], True
    settings = QtCore.QSettings(str(tmp_path / "settings.ini"), QtCore.QSettings.IniFormat)
    w = MainWindow(settings, instrument="donghua")
    w.resize(1180, 800)
    w.show()
    wait(qapp, lambda: w.drt_page.core is not None)
    yield w
    w.close()


# ------------------------------------------------------------------ 合成数据助手
def _write_donghua_cv_txt(path: Path):
    lines = []
    for k in range(1, 4):
        lines.append(f"Segment{k}(循环伏安法(Multiple CV))")
        lines.append("E(V),I(A)")
        e = np.concatenate([np.linspace(2.5, 4.3, 30), np.linspace(4.3, 2.5, 30)])
        cur = 1e-3 * np.sqrt(0.1 * k) * np.sin(np.linspace(0, 2 * np.pi, len(e)))
        for a, b in zip(e, cur):
            lines.append(f"{a:.5f},{b:.6e}")
    path.write_bytes(("\r\n".join(lines) + "\r\n").encode("utf-8"))
    return path


def _write_chi_cv_txt(path: Path, scan_rate: float = 2e-4):
    s1 = np.linspace(2.0, 0.01, 25)
    s2 = np.linspace(0.01, 2.0, 25)[1:]
    s3 = np.linspace(2.0, 0.01, 25)[1:]
    s4 = np.linspace(0.01, 2.0, 25)[1:]
    E = np.concatenate([s1, s2, s3, s4])
    scale = np.sqrt(scan_rate / 1e-4)
    I = 1e-4 * scale * np.sin(np.linspace(0, 4 * np.pi, len(E)))
    lines = [
        "May 13, 2025   18:04:26",
        "Cyclic Voltammetry",
        r"File: c:\data\cv.bin",
        "Instrument Model:  CHI604E",
        "",
        "Init E (V) = 2",
        "High E (V) = 2",
        "Low E (V) = 0.01",
        "Init P/N = N",
        f"Scan Rate (V/s) = {scan_rate:g}",
        "Segment = 4",
        "Sample Interval (V) = 0.001",
        "Quiet Time (sec) = 2",
        "",
        "Potential/V, Current/A",
        "",
    ] + [f"{e:.4f}, {cur:.6e}" for e, cur in zip(E, I)]
    path.write_bytes(("\r\n".join(lines) + "\r\n").encode("utf-8"))
    return path


def _write_chi_eis_txt(path: Path, init_e: float, r_ct: float = 35.0, n_freq: int = 21):
    f = np.logspace(5, -1, n_freq)
    z = zarc(f, 2.2, r_ct, 3e-4, 45.0, 0.25)
    mag = np.abs(z)
    phase = np.degrees(np.angle(z))
    lines = [
        "Oct. 28, 2024   19:30:57",
        "A.C. Impedance",
        r"File: c:\data\eis.bin",
        "Instrument Model:  CHI604E",
        "",
        f"Init E (V) = {init_e}",
        "High Frequency (Hz) = 1e+5",
        "Low Frequency (Hz) = 0.1",
        "Amplitude (V) = 0.005",
        "Quiet Time (sec) = 0",
        "",
        'Freq/Hz, Z\'/ohm, Z"/ohm, Z/ohm, Phase/deg',
        "",
    ] + [f"{f[i]:.6e}, {z.real[i]:.6e}, {z.imag[i]:.6e}, {mag[i]:.6e}, {phase[i]:.2f}" for i in range(n_freq)]
    path.write_bytes(("\r\n".join(lines) + "\r\n").encode("utf-8"))
    return path


def _make_chi_eis_folder(folder: Path):
    folder.mkdir(parents=True, exist_ok=True)
    specs = [
        ("E01_OCP.txt", 3.012, 25.0),
        ("E02_FC4500.txt", 4.5, 30.0),
        ("E03_C3500.txt", 3.5, 38.0),
        ("E04_C4000.txt", 4.0, 42.0),
        ("E05_D3500.txt", 3.5, 36.0),
    ]
    for name, v, rct in specs:
        _write_chi_eis_txt(folder / name, init_e=v, r_ct=rct)
    return folder


# ------------------------------------------------------------------ B1: 仪器选择与切换
def test_instrument_chooser_and_env_override(qapp, tmp_path, monkeypatch):
    from ecsuite.ui.instrument import (
        InstrumentChooserDialog,
        needs_instrument_chooser,
        resolve_startup_instrument,
    )

    s = QtCore.QSettings(str(tmp_path / "first.ini"), QtCore.QSettings.IniFormat)
    monkeypatch.delenv("ECSUITE_INSTRUMENT", raising=False)
    assert needs_instrument_chooser(s) is True

    # 设置环境变量后不弹窗
    called = []
    class _ForbiddenDlg(InstrumentChooserDialog):
        def exec_(self):
            called.append(True)
            return QtWidgets.QDialog.Rejected

    monkeypatch.setenv("ECSUITE_INSTRUMENT", "chi")
    assert needs_instrument_chooser(s) is False
    assert resolve_startup_instrument(s, dialog_cls=_ForbiddenDlg) == "chi"
    assert not called

    # 未设置环境变量、未保存：弹窗选择“辰华”且不记住 → 不写入 QSettings
    monkeypatch.delenv("ECSUITE_INSTRUMENT")
    class _PickChiNoRemember(InstrumentChooserDialog):
        def exec_(self):
            self.ck_remember.setChecked(False)
            self.bt_chi.click()
            return QtWidgets.QDialog.Accepted

    assert resolve_startup_instrument(s, dialog_cls=_PickChiNoRemember) == "chi"
    assert needs_instrument_chooser(s) is True

    # 弹窗直接关闭 → 默认东华，不写入
    class _CloseDlg(InstrumentChooserDialog):
        def exec_(self):
            self.reject()
            return QtWidgets.QDialog.Rejected

    assert resolve_startup_instrument(s, dialog_cls=_CloseDlg) == "donghua"
    assert needs_instrument_chooser(s) is True

    # 弹窗选择“辰华”并记住 → 写入 QSettings，下次不再弹
    class _PickChiRemember(InstrumentChooserDialog):
        def exec_(self):
            assert self.ck_remember.isChecked() is True
            self.bt_chi.click()
            return QtWidgets.QDialog.Accepted

    assert resolve_startup_instrument(s, dialog_cls=_PickChiRemember) == "chi"
    assert needs_instrument_chooser(s) is False
    assert resolve_startup_instrument(s, dialog_cls=_ForbiddenDlg) == "chi"
    assert not called


def test_instrument_switch_emits_and_updates_pages(win, qapp):
    seen = []
    win.instrument_changed.connect(seen.append)

    assert win.instrument == "donghua"
    assert "东华" in win.windowTitle() and "东华" in win.bt_instrument.text() and "东华" in win.lb_inst.text()
    assert win.eis_page.ed_in.mode == "file"
    assert "东华 .xml" in win.method_page.lb_output.text()

    win.bt_instrument.click()
    assert seen == ["chi"]
    assert win.instrument == "chi"
    assert win.settings.value("instrument") == "chi"
    assert "辰华" in win.windowTitle() and "辰华" in win.bt_instrument.text() and "辰华" in win.lb_inst.text()
    assert win.eis_page.ed_in.mode == "dir"
    assert win.cv_page.instrument == "chi"
    assert "辰华 .mcr" in win.method_page.lb_output.text()

    win.bt_instrument.click()
    assert seen == ["chi", "donghua"]
    assert win.eis_page.ed_in.mode == "file"


# ------------------------------------------------------------------ B2: CV 页面（东华 txt & 辰华 txt & 格式不匹配）
def test_cv_page_donghua_txt_and_chi_txt_with_scan_rate(win, qapp, tmp_path):
    from ecsuite.ui.widgets import Msg

    # 1. 东华 txt
    dh_txt = _write_donghua_cv_txt(tmp_path / "dh_cv.txt")
    cvp, diff = win.cv_page, win.diff_page
    win.show_page("cv")
    cvp.sw_figs.setChecked(False)
    cvp.ed_xlsx.setText(str(dh_txt))
    cvp.run()
    wait(qapp, idle(cvp))
    assert (tmp_path / "dh_cv.zip").exists()
    assert "共 3 个 Segment" in cvp.banner.label.text()

    # 2. 在东华模式下喂入辰华 txt：点“取消”不运行也不切换
    chi_txt = _write_chi_cv_txt(tmp_path / "chi_cv.txt", scan_rate=2e-4)
    Msg.history.clear()
    Msg.ask_answer = False
    cvp.ed_xlsx.setText(str(chi_txt))
    cvp.run()
    assert win.instrument == "donghua"
    assert any("这像是辰华数据" in m[2] for m in Msg.history)
    assert not (tmp_path / "chi_cv.zip").exists()

    # 3. 点“切换并继续”：自动切到辰华、完成处理、日志显示扫速、送到扩散页自动填入扫速
    Msg.ask_answer = True
    cvp.run()
    wait(qapp, idle(cvp))
    assert win.instrument == "chi"
    assert (tmp_path / "chi_cv.zip").exists()
    assert "检测到扫速" in cvp.log.toPlainText()
    cvp._to_diffusion()
    assert win.current == "diffusion"
    assert diff.ed_v.text().strip() == "0.0002"

    # 4. 未知格式报错
    bad = tmp_path / "unknown.txt"
    bad.write_text("not electrochemical data\n1,2\n", encoding="utf-8")
    Msg.history.clear()
    cvp.ed_xlsx.setText(str(bad))
    cvp.run()
    assert Msg.history[-1][0] == "error" and "无法识别" in Msg.history[-1][2]


# ------------------------------------------------------------------ B3: EIS 页面 CHI 文件夹 + DRT 联动 + 不匹配
def test_eis_page_chi_folder_split_send_drt_and_mismatch(win, qapp, tmp_path):
    from ecsuite.ui.widgets import Msg

    chi_dir = _make_chi_eis_folder(tmp_path / "LFP_chi")
    out_dir = tmp_path / "out"
    out_dir.mkdir()
    win.set_instrument("chi")
    win.show_page("eis")
    eis, drt = win.eis_page, win.drt_page

    eis.ed_in.setText(str(chi_dir))
    # 选中文件夹后即在日志区显示预览
    assert "[预览]" in eis.log.toPlainText() and "E01_OCP.txt" in eis.log.toPlainText()
    eis.ed_out.setText(str(out_dir))

    # 拆分并送入 DRT 页面
    eis.run_send()
    wait(qapp, idle(eis))
    assert (out_dir / "LFP_chi_eis_txt.zip").exists()
    assert (out_dir / "LFP_chi_DRT输入" / "drt_manifest.json").exists()
    assert win.current == "drt" and drt.ed_in.path() == str(out_dir / "LFP_chi_DRT输入")
    assert "共 5 条谱" in drt.link_banner.label.text()

    # DRT 实际跑通
    drt._run_or_stop()
    wait(qapp, idle(drt))
    drt_zip = out_dir / "LFP_chi_DRT输入_DRT结果.zip"
    assert drt_zip.exists() and "成功 5 个" in drt.banner.label.text()

    # 一键拆分 + DRT
    win.show_page("eis")
    eis.run_one_click()
    wait(qapp, idle(eis))
    one_zip = out_dir / "LFP_chi_EIS分段+DRT.zip"
    assert one_zip.exists() and "一键拆分 + DRT 完成" in eis.banner.label.text()

    # CHI 模式下指向只有东华文件的文件夹 → 提示切换到东华
    dh_only = tmp_path / "dh_only"
    dh_only.mkdir()
    dh_file = dh_only / "dh_eis.txt"
    dh_file.write_text("Segment1(控制电位EIS)\r\nFreq(Hz),Zre(Ω),Zim(Ω),E(V)\r\n100,10,-5,3.5\r\n", encoding="utf-8")
    Msg.history.clear()
    Msg.ask_answer = False
    eis.ed_in.setText(str(dh_only))
    eis.run_split()
    assert win.instrument == "chi"
    assert any("切换到东华" in m[2] for m in Msg.history)


# ------------------------------------------------------------------ B4 & Task C: 真实控件驱动 + 手写期望（T1）
def _dump_dh_steps(xml_bytes: bytes):
    import xml.etree.ElementTree as ET
    root = ET.fromstring(xml_bytes)
    out = []

    def walk(el, depth=0):
        bv = el.find("BaseView")
        if bv is not None:
            params = {
                (u.attrib["ParamId"], u.attrib["ParamName"].strip()): u.attrib["ParamValue"]
                for u in bv.findall("./UIParamList/UIParam")
                if u.attrib.get("ParamValue", "") != ""
            }
            out.append((depth, bv.attrib.get("ExperimentName", ""), params))
        for ch in el.findall("ExperimentInfo"):
            walk(ch, depth + 1)

    for ch in root.findall("ExperimentInfo"):
        walk(ch, 0)
    return out


def test_t1_method_page_real_widgets_chi_anode_insitu(win, qapp, tmp_path):
    win.set_instrument("chi")
    win.show_page("method")
    mp = win.method_page
    mp.rb_insitu.click()
    mp.rb_anode.click()
    mp.ed_upper.setText("3.0")
    mp.ed_lower.setText("0.01")
    mp.ed_current_ma.setText("0.1")
    mp.ed_folder.setText(r"C:\chi\anode")
    mp.ed_discharge_pts.setPlainText("1.5\n0.01")
    mp.ed_charge_pts.setPlainText("0.5\n3.0")

    assert mp.check_and_preview() is True
    # 1 OCP + 2 化成 CP + 1 化成后 OCP + 2*(CP+EIS) 放电 + 2*(CP+EIS) 充电 = 12 步
    assert mp.tbl_preview.rowCount() == 12
    assert mp.bt_save.isEnabled()

    dest = tmp_path / "anode_insitu.mcr"
    notes = []
    mp.notify.connect(lambda *a: notes.append(a))
    mp.save_to_file(dest)
    raw = dest.read_bytes()
    assert b"\r\r\n" not in raw and raw.endswith(b"\r\nend\r\n")
    text = raw.decode("ascii")
    assert text.startswith("folder: C:\\chi\\anode\r\nfileoverride\r\n\r\n")
    # 手写关键片段核对：化成先放(n)后充(p)，阶梯先放 1.5/0.01 再充 0.5/3
    assert "tech=cp\r\nic=0.0001\r\nia=0.0001\r\neh=3\r\nel=0.01\r\npn=n\r\n" in text
    assert "save=P02_FD10\r\ntsave=P02_FD10\r\n" in text
    assert "save=P03_FC3000\r\ntsave=P03_FC3000\r\n" in text
    assert "save=E04_OCP\r\ntsave=E04_OCP\r\n" in text
    assert "eh=3\r\nel=1.5\r\npn=n\r\n" in text and "save=E06_D1500\r\n" in text
    assert "eh=0.5\r\nel=0.01\r\npn=p\r\n" in text and "save=E10_C500\r\n" in text
    assert "eh=3\r\nel=0.01\r\npn=p\r\n" in text and "save=E12_C3000\r\n" in text
    assert notes and notes[-1][0] == "方法已保存"


def test_t1_method_page_real_widgets_donghua_cathode_insitu(win, qapp, tmp_path):
    win.set_instrument("donghua")
    win.show_page("method")
    mp = win.method_page
    mp.rb_insitu.click()
    mp.rb_cathode.click()
    mp.ed_upper.setText("4.3")
    mp.ed_lower.setText("2.5")
    mp.ed_current_ma.setText("0.05")
    mp.ed_charge_pts.setPlainText("3.5\n4.3")
    mp.ed_discharge_pts.setPlainText("3.5\n2.5")

    assert mp.check_and_preview() is True
    assert mp.tbl_preview.rowCount() == 12
    dest = tmp_path / "cathode_insitu.xml"
    mp.save_to_file(dest)

    steps = _dump_dh_steps(dest.read_bytes())
    # 1 外层循环 + 3 子循环 + 12 实验 = 16 节点
    assert len(steps) == 16
    # 手写检查 6 个恒电流节点的 (电流 mA, 比较符, 截止电位, 持续时间, 优先级)
    cps = [p for _, name, p in steps if name == "恒电流"]
    assert [
        (p[("25", "阶跃电位(V)")], p[("76", "电位(V)")], p[("77", "电位(V)")], p[("10", "持续时间(s)")], p[("165", "优先级")])
        for p in cps
    ] == [
        ("0.05", "≥", "4.3", "720000", "电压"),
        ("-0.05", "≤", "2.5", "720000", "电压"),
        ("0.05", "≥", "3.5", "720000", "电压"),
        ("0.05", "≥", "4.3", "720000", "电压"),
        ("-0.05", "≤", "3.5", "720000", "电压"),
        ("-0.05", "≤", "2.5", "720000", "电压"),
    ]


def test_t1_method_page_real_widgets_chi_cv_cathode_and_dh_cv_anode(win, qapp, tmp_path):
    # 1. CHI CV 正极
    win.set_instrument("chi")
    win.show_page("method")
    mp = win.method_page
    mp.rb_cv.click()
    mp.rb_cathode.click()
    mp.ed_upper.setText("4.3")
    mp.ed_lower.setText("2.5")
    mp.ed_folder.setText(r"C:\chi\cv_cat")

    assert mp.check_and_preview() is True
    assert mp.tbl_preview.rowCount() == 7           # 1 LSV + 6 CV
    dest_chi = tmp_path / "chi_cv_cat.mcr"
    mp.save_to_file(dest_chi)
    raw = dest_chi.read_bytes()
    assert b"\r\r\n" not in raw and raw.endswith(b"\r\nend\r\n")
    text = raw.decode("ascii")
    assert "tech=lsv\r\neio\r\nef=2.5\r\nv=0.0001\r\nautosens\r\nqt=0\r\nrun\r\nsave=CV00_OCP\r\ntsave=CV00_OCP\r\n" in text
    assert "tech=cv\r\nei=2.5\r\neh=4.3\r\nel=2.5\r\nef=4.3\r\npn=p\r\nv=0.0001\r\ncl=6\r\nsi=0.001\r\n" in text
    assert "v=0.001\r\ncl=4\r\nrun\r\nsave=CV06_1\r\ntsave=CV06_1\r\n" in text

    # 2. 东华 CV 负极
    win.set_instrument("donghua")
    mp.rb_cv.click()
    mp.rb_anode.click()
    mp.ed_upper.setText("2.0")
    mp.ed_lower.setText("0.01")

    assert mp.check_and_preview() is True
    assert mp.tbl_preview.rowCount() == 7
    dest_dh = tmp_path / "dh_cv_anode.xml"
    mp.save_to_file(dest_dh)
    steps = _dump_dh_steps(dest_dh.read_bytes())
    cvs = [p for _, name, p in steps if name == "循环伏安法(Multiple CV)"]
    assert len(cvs) == 6
    assert cvs[0][("48", "最初电位(V)")] == "0" and cvs[0][("52", "最初电位(V)")] == "vs OC"
    assert cvs[0][("61", "最初电位(V)")] == "最初电位(V)" and cvs[0][("56", "循环次数")] == "3"
    assert cvs[0][("49", "顶点电位1")] == "2" and cvs[0][("50", "顶点电位2")] == "0.01"
    assert [c[("44", "扫描速率(V/s)")] for c in cvs] == ["0.0001", "0.0002", "0.0004", "0.0006", "0.0008", "0.001"]
    assert cvs[1][("61", "最初电位(V)")] == "不使用" and cvs[1][("56", "循环次数")] == "2"


def test_s1_method_page_switch_insitu_to_cv_via_click(win, qapp):
    import json

    win.set_instrument("chi")
    win.show_page("method")
    mp = win.method_page
    mp.rb_insitu.click()
    mp.rb_cathode.click()
    mp.ed_upper.setText("4.5")
    mp.ed_lower.setText("2.5")
    mp.ed_current_ma.setText("0.1")
    mp.ed_folder.setText(r"C:\chi\s1")
    mp.ed_charge_pts.setPlainText("3.5\n4.5")
    assert mp.check_and_preview() is True
    assert mp.bt_save.isEnabled() and mp.tbl_preview.rowCount() > 0

    # S1 核心复现路径：点 CV 单选钮
    mp.rb_cv.click()
    assert mp.param_stack.currentIndex() == 1
    assert mp._cur_key == "method_state/chi_cv_cathode"
    assert not mp.bt_save.isEnabled()
    assert mp._rendered_bytes is None
    assert mp.tbl_preview.rowCount() == 0
    assert "预览就绪" not in mp.lb_summary.text()

    # 在 CV 面板修改上限不得污染原位 EIS 的 QSettings 键
    mp.ed_upper.setText("9.9")
    mp.rb_anode.click()                             # 触发保存当前 CV 状态
    saved_insitu = json.loads(win.settings.value("method_state/chi_insitu_cathode"))
    assert saved_insitu["upper"] == "4.5"


def test_s2_m1_m2_g3_g7_and_suggestions_in_method_page(win, qapp):
    from ecsuite.ui.widgets import Msg

    # 1. 东华默认 cp_time_limit = 720000，切到辰华自动变 100000（未手动编辑时）
    win.set_instrument("donghua")
    win.show_page("method")
    mp = win.method_page
    mp.rb_insitu.click()
    mp.rb_cathode.click()
    assert mp.ed_cp_limit.text() == "720000"
    assert "有效值 RMS" in mp.lb_amp.text()

    win.set_instrument("chi")
    assert mp.ed_cp_limit.text() == "100000"
    assert "半峰峰值" in mp.lb_amp.text()
    assert not mp.lb_folder_hint.isHidden() and "仪器电脑上已存在" in mp.lb_folder_hint.text()

    # 必填项留空 → 拦截并禁用保存
    Msg.history.clear()
    assert mp.check_and_preview() is False
    assert not mp.bt_save.isEnabled()
    assert any("必填项" in m[2] for m in Msg.history)

    # 2. S2: 充电点=下限 2.5 → CHI 拒绝；使用默认步长生成（2.6..4.5, 4.4..2.5）→ 通过
    mp.ed_upper.setText("4.5")
    mp.ed_lower.setText("2.5")
    mp.ed_current_ma.setText("0.1")
    mp.ed_folder.setText(r"C:\chi\lfp")
    mp.ed_charge_pts.setPlainText("2.5\n3.5\n4.5")
    Msg.history.clear()
    assert mp.check_and_preview() is False
    assert any("0.02 V" in m[2] for m in Msg.history)

    c_from, c_to, c_step = mp.step_dialog_defaults("charge", 0.1)
    d_from, d_to, d_step = mp.step_dialog_defaults("discharge", 0.1)
    assert (c_from, c_to) == ("2.6", "4.5")
    assert (d_from, d_to) == ("4.4", "2.5")
    mp.generate_points("charge", float(c_from), float(c_to), float(c_step))
    mp.generate_points("discharge", float(d_from), float(d_to), float(d_step))

    # 3. M1 + G7: 未填容量时始终显示黄色提示 + “建议填写容量”；汇总显示“初始段数应填 2”
    assert mp.check_and_preview() is True
    assert not mp.warn_banner.isHidden()
    assert "100000 s" in mp.warn_banner.label.text() and "建议填写容量" in mp.warn_banner.label.text()
    assert "初始段数』应填 2" in mp.lb_summary.text()

    # 填入超限容量 → 显示“每个恒流步拆成 2 段”
    mp.ed_capacity.setText("5")
    assert mp.check_and_preview() is True
    assert "每个恒流步拆成 2 段" in mp.lb_summary.text()

    # 4. G3: nan / inf 在 UI 端拦截
    mp.ed_f_low.setText("nan")
    Msg.history.clear()
    assert mp.check_and_preview() is False
    assert any("有限" in m[2] for m in Msg.history)
    mp.ed_f_low.setText("0.1")

    # 5. M2 + A2 + A6: CV 面板在东华与辰华间的字段显隐与启用状态
    mp.rb_cv.click()
    assert not mp.ed_cv_end.isHidden()
    assert "0.01 V" in mp.lb_cv_ocp_hint.text()

    win.set_instrument("donghua")
    mp.rb_cv.click()
    assert mp.ed_cv_end.isHidden()
    assert not mp.ed_cv_start.isEnabled()           # 东华开启 from_ocp 时禁用自定义起点
    assert "顶点 1" in mp.lb_cv_ocp_hint.text()
    mp.sw_from_ocp.setChecked(False)
    assert mp.ed_cv_start.isEnabled()


def test_g6_cv_page_multi_chi_files_to_diffusion(win, qapp, tmp_path):
    # 3 个不同扫速的 CHI CV 文件（故意乱序传入，验证按扫速升序合并并联动扩散系数页）
    f_5 = _write_chi_cv_txt(tmp_path / "cv_0p5.txt", scan_rate=5e-4)
    f_1 = _write_chi_cv_txt(tmp_path / "cv_0p1.txt", scan_rate=1e-4)
    f_2 = _write_chi_cv_txt(tmp_path / "cv_0p2.txt", scan_rate=2e-4)

    win.set_instrument("chi")
    win.show_page("cv")
    cvp, diff = win.cv_page, win.diff_page
    cvp.sw_figs.setChecked(False)
    cvp.set_input_files([f_5, f_1, f_2])
    cvp.run()
    wait(qapp, idle(cvp))

    assert cvp.last_zip and Path(cvp.last_zip).exists()
    log_txt = cvp.log.toPlainText()
    assert "cv_0p1.txt" in log_txt and "Segment 1–2" in log_txt
    assert "cv_0p2.txt" in log_txt and "Segment 3–4" in log_txt
    assert "cv_0p5.txt" in log_txt and "Segment 5–6" in log_txt

    cvp._to_diffusion()
    assert win.current == "diffusion"
    assert diff.ed_v.text().strip() == "0.0001 0.0002 0.0005"
    assert diff.ed_seg.text().strip() == "2 4 6"

    # 填入 n/A/C 后可直接完成 Randles–Ševčík 拟合
    diff.ed_n.setText("1"); diff.ed_A.setText("1.13"); diff.ed_C.setText("0.001")
    diff.run()
    assert "D_pos = " in diff.txt.toPlainText() and "D_neg = " in diff.txt.toPlainText()


# ------------------------------------------------------------------ --selftest (A7)
def test_main_selftest(tmp_path):
    report = tmp_path / "selftest_report.txt"
    env = os.environ.copy()
    env["QT_QPA_PLATFORM"] = "offscreen"
    proc = subprocess.run(
        [sys.executable, str(Path(__file__).resolve().parents[1] / "main.py"), "--selftest", str(report)],
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert proc.returncode == 0, f"stdout={proc.stdout}\nstderr={proc.stderr}"
    text = report.read_text(encoding="utf-8")
    assert text.startswith("SELFTEST OK"), text
    assert "methods=ok" in text


def test_license_box(win, monkeypatch):
    """侧边栏的“许可证”打开说明：写明 GPL-3.0、没有担保和源代码地址。"""
    seen = []
    monkeypatch.setattr(QtWidgets.QMessageBox, "exec_", lambda box: seen.append(box.text()))
    win.bt_license.click()
    assert len(seen) == 1
    for word in ("GPL-3.0", "没有任何担保", "https://github.com/TDChouQ/ECSuite", "THIRD_PARTY_NOTICES.md"):
        assert word in seen[0]
