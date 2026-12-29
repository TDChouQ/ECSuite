# -*- coding: utf-8 -*-
"""工程文件界面集成测试（offscreen）：
1. 存 → 读 → 再存内容相同（除 saved_at）
2. 充放电：真实合成 .cex，改高精度质量、圈号、峰窗口、倍率标注 → 保存 → 新窗口打开 → analyze 逐位相同
3. EIS 拟合：合成谱，手动分界点 + 固定参数 + 删一条谱 → 保存 → 重开 → 重新拟合参数逐位相同
4. 变动、缺失、重选文件夹找回、整个文件夹搬家（rel）
5. 坏 JSON、别的格式、更高版本、无效设置值 → 中文提示、不崩
6. 打开工程不改 QSettings 里的用户默认值
7. 原位 EIS 分段临时文件夹缺失时保留手动设置，重新送入后按谱名和分组对上
8. 其余 5 页（CV、EIS 分次测、DRT、扩散系数、活化能）往返、窗口标题、最近打开、忙保护、新建
"""
import json
import shutil
import struct
import time
from pathlib import Path

import numpy as np
import pandas as pd
import pytest
from PyQt5 import QtCore
from PyQt5.QtCore import Qt

from conftest import make_cv_excel, make_eis_excel, write_spectra
from ecsuite.core import project_file as pf
from ecsuite.core.cycler.curves import PeakWindow
from ecsuite.core.eisfit import parse_cdc
from ecsuite.ui.main_window import MainWindow
from ecsuite.ui.widgets import Msg


# ---------------------------------------------------------------- 工具
def wait(app, cond, timeout=60):
    t0 = time.time()
    while not cond():
        app.processEvents()
        time.sleep(0.01)
        assert time.time() - t0 < timeout, "等待超时"
    for _ in range(5):
        app.processEvents()


def all_idle(win):
    c = win.cycler_page
    f = win.fit_page
    return (
        not win._running()
        and not c._mode
        and not f._worker_mode
        and not c._timer.isActive()
        and c._pending is None
    )


def make_win(qapp, settings_path: Path, **kw) -> MainWindow:
    Msg.silent, Msg.history, Msg.ask_answer = True, [], True
    s = QtCore.QSettings(str(settings_path), QtCore.QSettings.IniFormat)
    w = MainWindow(settings=s, **kw)
    w.resize(980, 680)
    w.show()
    wait(qapp, lambda: w.drt_page.core is not None)
    return w


def _write_synthetic_cex(path: Path, mass_g: float = 0.0015) -> Path:
    """写出一个可被真实 load_cell 读取的多圈多倍率蓝电 V7 .cex 文件（含清晰 dQ/dV 峰）。"""
    v_range, i_range = 5, 5
    full = 32256
    h = bytearray(64)
    h[0:4] = b"\x10\x11\x09\x88"
    h[6] = 4
    struct.pack_into("<HHf", h, 0x18, v_range, i_range, mass_g)
    struct.pack_into("<I", h, 0x30, 1_750_000_000)
    struct.pack_into("<f", h, 0x38, 372.0)

    def step_rec(mode, prog, unix_t):
        return b"\xcd\xcc\xff\xff\x22\x00" + struct.pack("<H", 0x8000 | prog) + bytes([mode, 4, 0, 0]) + struct.pack("<I", unix_t)

    def ctrl_23(i_cnt, rate_c):
        return b"\xcc\xcc\xff\xff\x23\x00\x00\x00\x00\x00" + struct.pack("<hf", i_cnt, rate_c)

    def data_rec(tick, v_volt, i_cnt, q_ah, e_wh):
        v_cnt = int(round(v_volt * full / (2 * v_range)))
        return struct.pack("<Ihhff", tick, v_cnt, i_cnt, q_ah, e_wh)

    body = []
    v_d = np.linspace(1.0, 0.05, 160)
    q_d_base = 0.35e-3 * (0.45 / (1.0 + np.exp((v_d - 0.25) / 0.015)) + 0.55 / (1.0 + np.exp((v_d - 0.14) / 0.012)))
    q_d_base -= q_d_base[0]
    v_c = v_d[::-1]

    tick = 100
    unix_t = 1_750_000_000
    # 3 个倍率段 × 每段 2 圈 = 6 圈
    for rate_c in (0.1, 0.2, 0.5):
        scale = 1.0 - 0.15 * rate_c
        i_cnt = int(round(rate_c * 300))
        q_d = q_d_base * scale
        q_c = (q_d[-1] - q_d[::-1]) * 0.98
        for _ in range(2):
            body.append(step_rec(117, 2, unix_t))
            body.append(ctrl_23(-i_cnt, rate_c))
            for k in range(len(v_d)):
                tick += 500
                body.append(data_rec(tick, float(v_d[k]), -i_cnt, float(q_d[k]), float(q_d[k] * 0.2)))
            unix_t += 2000

            body.append(step_rec(118, 3, unix_t))
            body.append(ctrl_23(i_cnt, rate_c))
            for k in range(len(v_c)):
                tick += 500
                body.append(data_rec(tick, float(v_c[k]), i_cnt, float(q_c[k]), float(q_c[k] * 0.25)))
            unix_t += 2000

    path.write_bytes(bytes(h) + b"".join(body))
    return path


def _write_synthetic_eis(path: Path, cdc: str, params: dict[str, float], freq: np.ndarray, seed: int = 42) -> Path:
    circ = parse_cdc(cdc)
    z_clean = circ.impedance(freq, params)
    rng = np.random.default_rng(seed)
    sigma = 0.004 * np.abs(z_clean)
    z_noisy = z_clean + rng.normal(0.0, sigma) + 1j * rng.normal(0.0, sigma)
    np.savetxt(path, np.column_stack([freq, z_noisy.real, z_noisy.imag]), delimiter="\t", fmt="%.8g")
    return path


# ---------------------------------------------------------------- 1) 充放电逐位一致
def test_cycler_roundtrip_bit_exact(qapp, tmp_path):
    """合成 .cex，改高精度质量、圈号、峰窗口、倍率标注 → 保存 → 新窗口打开 → analyze 逐位相同。"""
    cex_path = _write_synthetic_cex(tmp_path / "cell_a.cex", mass_g=0.0015)
    proj_path = tmp_path / "cycler_work.ecsproj"

    w1 = make_win(qapp, tmp_path / "s1.ini", domain="battery", battery="land")
    try:
        c1 = w1.cycler_page
        w1.show_page("cycler/dqdv")
        c1.add_paths([cex_path])
        wait(qapp, lambda: all_idle(w1))
        assert len(c1.entries) == 1 and c1.entries[0]["result"] is not None

        # 改高精度质量（超过 6 位有效数字）、圈号、手动峰窗口、倍率标注、视图勾选
        exact_mass = 0.001234567891234567
        c1.entries[0]["settings"].mass_g = exact_mass
        c1.entries[0]["settings"].area_cm2 = 1.1309733552923256
        c1.entries[0]["settings"].nominal_mAh_g = 355.123456789
        c1.entries[0]["settings"].ce_mode = "discharge_first"
        c1.entries[0]["settings"].retention_ref = 2
        c1.entries[0]["settings"].rate_label_map = {"0.2C": "0.2C-手工"}
        c1.entries[0]["settings"].peak_windows = [
            PeakWindow("discharge", 0.11, 0.19, 0.145, 0.0),
            PeakWindow("charge", 0.21, 0.30, 0.255, 0.0),
        ]
        c1._on_cycles_text("1,2,4,6")
        c1.chk_chg.setChecked(False)
        c1.chk_overlay_dqdv.setChecked(True)
        c1.ed_vlo.setText("0.05")
        c1.ed_vhi.setText("0.8")
        c1.cb_gx.setCurrentIndex(1)
        c1.chk_origin.setChecked(False)
        c1.schedule("all")
        wait(qapp, lambda: all_idle(w1))

        r1 = c1.entries[0]["result"]
        assert r1 is not None

        assert w1.project.save_to(proj_path)
        assert "cycler_work" in w1.windowTitle()

        # 存 → 读 → 再存内容相同（除 saved_at）
        w2 = make_win(qapp, tmp_path / "s2.ini", domain="ec", instrument="donghua")
        try:
            assert w2.project.open_file(proj_path)
            wait(qapp, lambda: all_idle(w2))

            assert w2.domain == "battery"
            assert w2.current == "cycler"
            assert w2.cycler_page.view() == "dqdv"

            c2 = w2.cycler_page
            assert len(c2.entries) == 1
            assert c2.entries[0]["settings"].mass_g == exact_mass
            assert c2.entries[0]["settings"].rate_label_map == {"0.2C": "0.2C-手工"}
            assert c2.chk_chg.isChecked() is False
            assert c2.chk_overlay_dqdv.isChecked() is True
            assert c2.ed_vlo.text() == "0.05" and c2.ed_vhi.text() == "0.8"
            assert c2.cb_gx.currentData() == "capacity"
            assert c2.chk_origin.isChecked() is False

            r2 = c2.entries[0]["result"]
            assert r2 is not None
            pd.testing.assert_frame_equal(r1.summary, r2.summary, check_exact=True)
            assert len(r1.curves) == len(r2.curves)
            for a, b in zip(r1.curves, r2.curves):
                assert np.array_equal(a.x, b.x)
                assert np.array_equal(a.y, b.y)
            assert len(r1.dqdv) == len(r2.dqdv)
            for a, b in zip(r1.dqdv, r2.dqdv):
                assert np.array_equal(a.v, b.v)
                assert np.array_equal(a.d, b.d)
            assert len(r1.peak_windows) == len(r2.peak_windows)
            for a, b in zip(r1.peak_windows, r2.peak_windows):
                assert (a.kind, a.lo, a.hi, a.ref_v, a.ref_h) == (b.kind, b.lo, b.hi, b.ref_v, b.ref_h)

            proj_path2 = tmp_path / "cycler_work_resave.ecsproj"
            assert w2.project.save_to(proj_path2)
            d1 = pf.load_project(proj_path)
            d2 = pf.load_project(proj_path2)
            d1.pop("saved_at")
            d2.pop("saved_at")
            assert d1 == d2
        finally:
            w2.close()
    finally:
        w1.close()


# ---------------------------------------------------------------- 2) EIS 拟合逐位一致
def test_fit_roundtrip_bit_exact(qapp, tmp_path):
    """合成谱，手动分界点 + 固定一个参数 + 删一条谱 → 保存 → 重开 → 重新拟合参数逐位相同。"""
    freq = np.logspace(5, -2, 61)
    truth = {
        "R1": 2.5, "CPE1-T": 2e-5, "CPE1-P": 0.88,
        "R2": 15.0, "CPE2-T": 5e-4, "CPE2-P": 0.84,
        "R3": 45.0, "Wo1-R": 35.0, "Wo1-T": 6.0, "Wo1-P": 0.5,
    }
    p1 = _write_synthetic_eis(tmp_path / "spec_1.txt", "R(QR)(Q(RWo))", truth, freq, seed=11)
    p2 = _write_synthetic_eis(tmp_path / "spec_2.txt", "R(QR)(Q(RWo))", {**truth, "R2": 22.0}, freq, seed=22)
    p3 = _write_synthetic_eis(tmp_path / "spec_3.txt", "R(QR)(Q(RWo))", {**truth, "R3": 60.0}, freq, seed=33)
    proj_path = tmp_path / "fit_work.ecsproj"

    w1 = make_win(qapp, tmp_path / "f1.ini", domain="ec", instrument="donghua")
    try:
        f1 = w1.fit_page
        w1.show_page("fit")
        f1.load_from_paths([p1, p2, p3])
        assert len(f1.spectra) == 3

        # 选模板 double_wo、频率范围、权重
        f1.cb_template.setCurrentIndex(f1.cb_template.findData("double_wo"))
        f1.cb_weight.setCurrentIndex(f1.cb_weight.findData("proportional"))
        f1.ed_fmin.setText("0.05")
        f1.ed_fmax.setText("50000")

        # 删掉第 2 条谱（spec_2）
        f1._select_spectrum(1)
        f1.remove_current_spectrum()
        assert [s.name for s in f1.spectra] == ["spec_1", "spec_3"]

        # 在 spec_3（下标 1）设手动分界点 + 固定 R1 = 2.5123456789
        f1._select_spectrum(1)
        f1.overrides[1] = {
            "splits": [18, 42],
            "init": {"R1": 2.5123456789},
            "fixed": {"R1": 2.5123456789},
        }
        f1._refresh_spectra_table()
        f1._refresh_current_view()

        f1.fit_current()
        wait(qapp, lambda: all_idle(w1))
        res1 = f1.results[1]
        assert res1 is not None and res1.status != "失败"

        assert w1.project.save_to(proj_path)

        # 新窗口打开工程：不应自动拟合，但保留删谱、分界点、固定参数和选中谱
        w2 = make_win(qapp, tmp_path / "f2.ini", domain="ec", instrument="donghua")
        try:
            assert w2.project.open_file(proj_path)
            wait(qapp, lambda: all_idle(w2))
            f2 = w2.fit_page
            assert [s.name for s in f2.spectra] == ["spec_1", "spec_3"]
            assert f2._current_pos == 1
            assert f2.results == [None, None]  # 不自动拟合
            assert f2.overrides[1]["splits"] == [18, 42]
            assert f2.overrides[1]["fixed"]["R1"] == 2.5123456789
            assert f2.cb_template.currentData() == "double_wo"
            assert f2.cb_weight.currentData() == "proportional"
            assert f2.ed_fmin.text() == "0.05" and f2.ed_fmax.text() == "50000"

            # 重新拟合，参数逐位相同
            f2.fit_current()
            wait(qapp, lambda: all_idle(w2))
            res2 = f2.results[1]
            assert res2 is not None
            assert set(res1.params.keys()) == set(res2.params.keys())
            for k in res1.params:
                assert res1.params[k] == res2.params[k], f"参数 {k} 不一致：{res1.params[k]} != {res2.params[k]}"
        finally:
            w2.close()
    finally:
        w1.close()


# ---------------------------------------------------------------- 3) 打开工程不改 QSettings 默认值
def test_open_project_does_not_overwrite_qsettings_defaults(qapp, tmp_path):
    """打开含不同仪器、页面、参数的工程后，QSettings 里的用户默认值不变。"""
    cex_path = _write_synthetic_cex(tmp_path / "c.cex")
    freq = np.logspace(4, -1, 35)
    eis_path = _write_synthetic_eis(tmp_path / "e.txt", "R(QR)", {"R1": 3.0, "CPE1-T": 1e-4, "CPE1-P": 0.9, "R2": 20.0}, freq)
    proj_path = tmp_path / "diff_settings.ecsproj"

    # 窗口 1 构造与默认值完全不同的工程
    w1 = make_win(qapp, tmp_path / "w1.ini", domain="battery", battery="neware", instrument="chi")
    try:
        w1.cycler_page.add_paths([cex_path])
        wait(qapp, lambda: all_idle(w1))
        w1.cycler_page._on_cycles_text("1,3,5")
        w1.cycler_page.sp_dv.setValue(12.5)
        w1.cycler_page.show_view("gitt")

        w1.fit_page.load_from_paths([eis_path])
        w1.fit_page.cb_template.setCurrentIndex(w1.fit_page.findData("double_wo") if hasattr(w1.fit_page, "findData") else w1.fit_page.cb_template.findData("double_wo"))
        w1.fit_page.cb_weight.setCurrentIndex(w1.fit_page.cb_weight.findData("unit"))
        w1.fit_page.sw_origin.setChecked(False)

        w1.arr_page.cb_form.setCurrentIndex(w1.arr_page.cb_form.findData("T/R"))
        w1.arr_page.set_data([10.0, 25.0, 45.0], {"Rct": [50.0, 25.0, 12.0]})

        assert w1.project.save_to(proj_path)
    finally:
        w1.close()

    # 窗口 2 先设好用户的 QSettings 默认值
    ini2 = tmp_path / "w2.ini"
    s2 = QtCore.QSettings(str(ini2), QtCore.QSettings.IniFormat)
    s2.setValue("domain", "ec")
    s2.setValue("instrument", "donghua")
    s2.setValue("battery_instrument", "land")
    s2.setValue("ui/page_ec", "eis")
    s2.setValue("ui/cycler_view", "cycling")
    s2.setValue("cycler/cycles", "1,2")
    s2.setValue("cycler/dv_mV", 5.0)
    s2.setValue("fit/template", "auto")
    s2.setValue("fit/weighting", "modulus")
    s2.setValue("fit/origin", True)
    s2.setValue("arrhenius/form", "1/R")
    s2.sync()

    w2 = make_win(qapp, ini2)
    try:
        # 记录打开工程前的所有键；方法生成器切换仪器时照常存它自己填的内容，那不是工程里的值
        before = {k: w2.settings.value(k) for k in w2.settings.allKeys() if not k.startswith(("project/", "bmethod/", "method"))}
        assert w2.project.open_file(proj_path)
        wait(qapp, lambda: all_idle(w2))
        after = {k: w2.settings.value(k) for k in w2.settings.allKeys() if not k.startswith(("project/", "bmethod/", "method"))}
        assert after == before
        # 确认界面上确实应用了工程里的值
        assert w2.domain == "battery" and w2.battery_instrument == "neware" and w2.instrument == "chi"
        assert w2.cycler_page.opts.cycles_text == "1,3,5"
        assert w2.fit_page.cb_template.currentData() == "double_wo"
        assert w2.arr_page.cb_form.currentData() == "T/R"
    finally:
        w2.close()


# ---------------------------------------------------------------- 4) 缺失/变动/无效值/重定位
def test_missing_changed_relocate_and_invalid_values(qapp, tmp_path):
    """坏文件、无效设置值不崩且有中文提示；缺失时支持重新选择文件夹找回；变动时提示。"""
    freq = np.logspace(4, -1, 35)
    eis_dir = tmp_path / "orig_dir"
    eis_dir.mkdir()
    eis_file = _write_synthetic_eis(eis_dir / "s1.txt", "R(QR)", {"R1": 2.0, "CPE1-T": 1e-4, "CPE1-P": 0.9, "R2": 20.0}, freq)
    proj = tmp_path / "p.ecsproj"

    w = make_win(qapp, tmp_path / "s.ini")
    try:
        w.fit_page.load_from_paths([eis_file])
        assert w.project.save_to(proj)

        # 坏 JSON / 别的格式 / 更高版本 → 弹窗提示中文错误，不崩
        for name, content in (
            ("bad.ecsproj", "{broken"),
            ("other.ecsproj", json.dumps({"format": "nope", "format_version": 1})),
            ("v99.ecsproj", json.dumps({"format": pf.FORMAT, "format_version": 99})),
        ):
            fp = tmp_path / name
            fp.write_text(content, encoding="utf-8")
            Msg.history.clear()
            assert w.project.open_file(fp) is False
            assert Msg.history and Msg.history[-1][0] == "error"

        # 移走数据文件到新文件夹，用“重新选择文件夹…”找回
        alt_dir = tmp_path / "alt_dir"
        alt_dir.mkdir()
        shutil.move(str(eis_file), str(alt_dir / eis_file.name))
        Msg.history.clear()
        Msg.ask_answer = True
        w.project._pick_relocate_dir_fn = lambda _: str(alt_dir)
        assert w.project.open_file(proj) is True
        wait(qapp, lambda: all_idle(w))
        assert len(w.fit_page.spectra) == 1
        assert Path(w.fit_page._last_import_sources[0]) == alt_dir / eis_file.name
        assert any("找不到" in h[2] for h in Msg.history)

        # 改数据文件 1 字节 → 弹窗报变动并在页面 Banner / 日志记录
        shutil.move(str(alt_dir / eis_file.name), str(eis_file))
        raw = eis_file.read_bytes()
        eis_file.write_bytes(raw + b" ")
        Msg.history.clear()
        w.project._pick_relocate_dir_fn = None
        assert w.project.open_file(proj) is True
        wait(qapp, lambda: all_idle(w))
        assert any("变动" in h[2] for h in Msg.history)
        assert "变动" in w.fit_page.log.toPlainText()

        # 无效的设置值 → 中文提示、不崩、落回默认
        doc = pf.load_project(proj)
        doc["domain"] = "mars"
        doc["pages"]["fit"]["template"] = "nonexistent_circuit"
        doc["pages"]["fit"]["weighting"] = "bad_weight"
        doc["pages"]["cycler"] = {"options": {"cycles_text": 12345, "dqdv": {"dv_mV": -99}}, "files": []}
        bad_vals = tmp_path / "bad_vals.ecsproj"
        pf.save_project(bad_vals, doc)
        Msg.history.clear()
        assert w.project.open_file(bad_vals) is True
        wait(qapp, lambda: all_idle(w))
        assert w.fit_page.cb_template.currentData() == "auto"
        assert w.fit_page.cb_weight.currentData() == "modulus"
        assert any("无效" in h[2] for h in Msg.history)
    finally:
        w.close()


# ---------------------------------------------------------------- 5) 原位 EIS 分段临时文件夹缺失 → 保留手动设置
def test_eis_link_missing_preserves_overrides_until_resent(qapp, tmp_path):
    """原位 EIS 分段送入拟合后删掉临时文件夹：重开有提示且保留分界点/固定参数，重新送入后按谱名和分组对上。"""
    excel = make_eis_excel(tmp_path / "insitu.xlsx")
    out_dir = tmp_path / "eis_out"
    proj = tmp_path / "link.ecsproj"

    w1 = make_win(qapp, tmp_path / "l1.ini")
    try:
        w1.eis_page.ed_in.setText(str(excel))
        w1.eis_page.ed_out.setText(str(out_dir))
        w1.eis_page.run_send_fit()
        wait(qapp, lambda: all_idle(w1))
        f1 = w1.fit_page
        assert len(f1.spectra) >= 6
        drt_dir = Path(f1._last_import_sources[0])
        assert drt_dir.is_dir()

        # 在第 3 条谱上设手动分界点与固定参数
        target_spec = f1.spectra[2]
        f1._select_spectrum(2)
        f1.overrides[2] = {"splits": [10, 22], "fixed": {"R1": 2.55}}
        assert w1.project.save_to(proj)

        # 删掉分段生成的 _DRT输入 目录
        shutil.rmtree(drt_dir)

        w2 = make_win(qapp, tmp_path / "l2.ini")
        try:
            Msg.history.clear()
            Msg.ask_answer = False  # 跳过重选文件夹
            assert w2.project.open_file(proj) is True
            wait(qapp, lambda: all_idle(w2))

            assert any("原位 EIS 分段的临时文件" in h[2] for h in Msg.history)
            assert w2.fit_page._pending_link_state is not None
            # 额外塞一条对不上的谱设置，验证“对不上的写明”
            w2.fit_page._pending_link_state["overrides"].append(
                {"key": ["charge", "ghost_spectrum", 0], "splits": [5, 10]}
            )

            # 在分段页重新送入拟合 → 手动分界点按 (group, name) 恢复，ghost_spectrum 写明未对上
            w2.eis_page.run_send_fit()
            wait(qapp, lambda: all_idle(w2))
            f2 = w2.fit_page
            pos = next(i for i, s in enumerate(f2.spectra) if s.group == target_spec.group and s.name == target_spec.name)
            assert f2.overrides[pos]["splits"] == [10, 22]
            assert f2.overrides[pos]["fixed"]["R1"] == 2.55
            assert "ghost_spectrum" in f2.log.toPlainText()
        finally:
            w2.close()
    finally:
        w1.close()


# ---------------------------------------------------------------- 6) 其余 5 页 + 菜单/最近打开/新建/忙保护
def test_other_pages_menu_recent_new_and_busy_guard(qapp, tmp_path):
    """CV、EIS（含分次测）、DRT、扩散系数、活化能全往返，及最近打开、新建、忙保护。"""
    cv_xlsx = make_cv_excel(tmp_path / "cv.xlsx", n_seg=4)
    eis1 = make_eis_excel(tmp_path / "eis1.xlsx")
    eis2 = make_eis_excel(tmp_path / "eis2.xlsx")
    drt_dir = write_spectra(tmp_path / "drt_in", n=2)
    extrema = tmp_path / "segment_extrema.xlsx"
    extrema.write_bytes(b"placeholder")
    proj = tmp_path / "all_pages.ecsproj"

    w1 = make_win(qapp, tmp_path / "all1.ini")
    try:
        # CV
        w1.cv_page.set_input_files([cv_xlsx])
        w1.cv_page.ed_out.setText(str(tmp_path / "cv_out"))
        w1.cv_page.sw_figs.setChecked(False)
        w1.cv_page.loop_card.ed_rates.setText("0.1 0.2")
        w1.cv_page.loop_card.ed_counts.setText("2")
        w1.cv_page.kin_card.ed_range["anodic"].setText("3.5 4.1")

        # EIS 分次测
        w1.eis_page.sw_multi.setChecked(True)
        w1.eis_page.parts.add_paths([str(eis1), str(eis2)])
        w1.eis_page.parts.parts[0]["direction"] = "discharge"
        w1.eis_page.parts.parts[0]["initial"] = 3
        w1.eis_page.parts.parts[1]["direction"] = "charge"
        w1.eis_page.parts.parts[1]["initial"] = 0
        w1.eis_page.parts.refresh()
        w1.eis_page.sw_three.setChecked(True)
        w1.eis_page.ed_th.setText("0.25")
        w1.eis_page.cb_sign.setCurrentIndex(w1.eis_page.cb_sign.findData("flip"))

        # DRT
        w1.drt_page.ed_in.setText(str(drt_dir))
        w1.drt_page.cb_disc.setCurrentText("C2 Matern")
        w1.drt_page.ed_lam.setText("0.0025")
        w1.drt_page.sw_origin.setChecked(True)
        w1.drt_page.ed_zip.setText(str(tmp_path / "my_drt.zip"))
        w1.drt_page._zip_user_set = True

        # 扩散系数
        w1.diff_page.ed_extrema.setText(str(extrema))
        w1.diff_page.ed_v.setText("0.1 0.2 0.5")
        w1.diff_page.ed_seg.setText("1 2 3")
        w1.diff_page.ed_n.setText("2")
        w1.diff_page.ed_A.setText("1.13")
        w1.diff_page.ed_C.setText("0.001")

        # 活化能
        w1.arr_page.set_data([10.0, 25.0, 45.0], {"Rsei": [12.3, 8.1, 4.2], "Rct": [65.0, 30.0, 11.5]},
                             tips=["LFP_10", "LFP_25", "LFP_45"])
        w1.arr_page.cb_form.setCurrentIndex(w1.arr_page.cb_form.findData("T/R"))

        w1.show_page("drt")
        assert w1.project.save_to(proj)

        # 新窗口恢复并校验全部 5 页
        w2 = make_win(qapp, tmp_path / "all2.ini")
        try:
            assert w2.project.open_file(proj)
            wait(qapp, lambda: all_idle(w2))
            assert w2.current == "drt"
            assert "all_pages" in w2.windowTitle()

            assert w2.cv_page._resolve_input_files() == [str(cv_xlsx)]
            assert w2.cv_page.sw_figs.isChecked() is False
            assert w2.cv_page.loop_card.ed_rates.text() == "0.1 0.2"
            assert w2.cv_page.kin_card.ed_range["anodic"].text() == "3.5 4.1"

            assert w2.eis_page.sw_multi.isChecked() is True
            assert len(w2.eis_page.parts.parts) == 2
            assert w2.eis_page.parts.parts[0]["direction"] == "discharge"
            assert w2.eis_page.parts.parts[0]["initial"] == 3
            assert w2.eis_page.parts.parts[1]["direction"] == "charge"
            assert w2.eis_page.ed_th.text() == "0.25"
            assert w2.eis_page.cb_sign.currentData() == "flip"

            assert Path(w2.drt_page.ed_in.path()) == drt_dir
            assert w2.drt_page.cb_disc.currentText() == "C2 Matern"
            assert w2.drt_page.ed_lam.text() == "0.0025"
            assert w2.drt_page.sw_origin.isChecked() is True
            assert w2.drt_page.ed_zip.text() == str(tmp_path / "my_drt.zip")

            assert Path(w2.diff_page.ed_extrema.path()) == extrema
            assert w2.diff_page.ed_v.text() == "0.1 0.2 0.5"
            assert w2.diff_page.ed_n.text() == "2"

            assert w2.arr_page.names() == ["Rsei", "Rct"]
            assert w2.arr_page.table.item(0, 0).text() == "10"
            assert w2.arr_page.table.item(0, 0).toolTip() == "LFP_10"
            assert w2.arr_page.cb_form.currentData() == "T/R"

            # 最近打开菜单：最多 8 条，不存在的变灰
            fake_missing = str(tmp_path / "deleted.ecsproj")
            w2.project._add_recent(fake_missing)
            menu = w2.project.build_menu()
            recent_sub = next(a.menu() for a in menu.actions() if a.menu() is not None)
            acts = recent_sub.actions()
            assert acts[0].isEnabled() is False  # deleted.ecsproj 变灰
            assert acts[1].isEnabled() is True   # all_pages.ecsproj 可点

            # 忙保护：模拟 worker 正在运行 → 打开 / 新建都拒绝并提示
            class _FakeWorker:
                def isRunning(self): return True
                def stop(self): pass
                def wait(self, *a): pass
            w2.drt_page.worker = _FakeWorker()
            Msg.history.clear()
            assert w2.project.open_file(proj) is False
            assert w2.project.new_project(confirm=False) is False
            assert len(Msg.history) == 2
            w2.drt_page.worker = None

            # 新建工程：清空各页并恢复原窗口标题
            Msg.ask_answer = True
            assert w2.project.new_project(confirm=True) is True
            assert "all_pages" not in w2.windowTitle()
            assert w2.cv_page._resolve_input_files() == []
            assert w2.drt_page.ed_in.path() == ""
            assert w2.diff_page.ed_extrema.path() == ""
            assert w2.arr_page.table.item(0, 0) is None or w2.arr_page.table.item(0, 0).text() == ""
        finally:
            w2.close()
    finally:
        w1.close()
