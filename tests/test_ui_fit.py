# -*- coding: utf-8 -*-
"""EIS 拟合页面界面测试（offscreen）：导入、模板/自定义、分界点、固定参数、批量、导出与联动。"""
import time
import zipfile
from pathlib import Path

import numpy as np
import pytest
from PyQt5 import QtCore
from PyQt5.QtCore import Qt

from conftest import make_eis_excel
from ecsuite.core.eisfit import parse_cdc


def wait(app, cond, timeout=60):
    t0 = time.time()
    while not cond():
        app.processEvents()
        time.sleep(0.01)
        assert time.time() - t0 < timeout, "等待超时"
    app.processEvents()


def idle(page):
    return lambda: not (page.worker and page.worker.isRunning())


def _write_synthetic_three_col(
    path: Path,
    cdc: str,
    params: dict[str, float],
    freq: np.ndarray,
    seed: int = 42,
) -> Path:
    circ = parse_cdc(cdc)
    z_clean = circ.impedance(freq, params)
    rng = np.random.default_rng(seed)
    sigma = 0.005 * np.abs(z_clean)
    z_noisy = z_clean + rng.normal(0.0, sigma) + 1j * rng.normal(0.0, sigma)
    np.savetxt(path, np.column_stack([freq, z_noisy.real, z_noisy.imag]), delimiter="\t", fmt="%.6g")
    return path


@pytest.fixture()
def win(qapp, tmp_path):
    from ecsuite.ui.main_window import MainWindow
    from ecsuite.ui.widgets import Msg

    Msg.silent, Msg.history, Msg.ask_answer = True, [], True
    settings = QtCore.QSettings(str(tmp_path / "settings.ini"), QtCore.QSettings.IniFormat)
    w = MainWindow(settings)
    w.resize(1220, 820)
    w.show()
    wait(qapp, lambda: w.drt_page.core is not None)
    yield w
    w.close()


def test_fit_page_single_custom_splits_fixed_and_theme(win, qapp, tmp_path):
    fit = win.fit_page
    win.show_page("fit")
    assert win.current == "fit" and win.nav["fit"].isChecked()

    # 1. 导入单条双弧 + 有限扩散合成三列 txt
    freq = np.logspace(5, -2, 65)
    p_true = {
        "R1": 3.0, "CPE1-T": 5e-6, "CPE1-P": 0.88, "R2": 22.0,
        "CPE2-T": 6e-4, "CPE2-P": 0.83, "R3": 55.0,
        "Wo1-R": 35.0, "Wo1-T": 4.0, "Wo1-P": 0.48,
    }
    txt = _write_synthetic_three_col(tmp_path / "cell_double.txt", "R(QR)(Q(RWo))", p_true, freq, seed=701)
    n = fit.load_from_paths([txt])
    assert n == 1 and len(fit.spectra) == 1
    assert fit.tbl_spectra.rowCount() == 1

    # 2. 自动模式拟合：应识别选用双弧并展示 AICc 提示与均方根残差 %
    idx_auto = fit.cb_template.findData("auto")
    fit.cb_template.setCurrentIndex(idx_auto)
    fit.fit_current()
    wait(qapp, idle(fit))
    res = fit.results[0]
    assert res is not None and res.status != "失败"
    assert res.template_key == "double_wo"
    assert "自动识别：已选用双弧" in fit.lb_auto_choice.text()
    assert "均方根残差" in fit.lb_fit_summary.text()
    assert "AICc" in fit.lb_notes.text()
    assert abs(res.params["R1"] - 3.0) / 3.0 < 0.05
    assert abs(res.params["R3"] - 55.0) / 55.0 < 0.05

    # 3. 切到固定模板 double_wo，再测试修改分界点自动重估初值（保持已固定参数不动）
    fit.cb_template.setCurrentIndex(fit.cb_template.findData("double_wo"))
    assert fit.tbl_params.rowCount() == 10
    # 先固定 R1 = 3.0
    fit.tbl_params.item(0, 1).setText("3.0")
    fit.tbl_params.item(0, 2).setCheckState(Qt.Checked)
    assert "R1" in fit.overrides[0]["fixed"]
    assert "✎" in fit.tbl_spectra.item(0, 1).text()

    # 修改分界点（模拟 spinbox 改变与画布拖动）
    assert len(fit._split_spins) >= 1
    old_r2_init = fit.tbl_params.item(3, 1).text()
    old_sp0 = fit._split_spins[0].value()
    new_sp0 = old_sp0 + 3 if old_sp0 < 30 else old_sp0 - 3
    fit._split_spins[0].setValue(new_sp0)
    qapp.processEvents()
    assert fit.overrides[0]["splits"][0] == new_sp0
    # 固定参数 R1 保持 3.0 不动
    assert fit.tbl_params.item(0, 2).checkState() == Qt.Checked
    assert float(fit.tbl_params.item(0, 1).text()) == pytest.approx(3.0)
    assert fit.lb_split_mode.text() == "已手动调整"
    assert old_r2_init != ""

    # 固定 R1 后拟合：自由度扣掉 1，表格显示“固定”
    fit.fit_current()
    wait(qapp, idle(fit))
    res_fix = fit.results[0]
    assert res_fix.params["R1"] == pytest.approx(3.0)
    assert res_fix.dof == 2 * res_fix.n_used - (res_fix.circuit.n_params - 1)
    assert fit.tbl_params.item(0, 4).text() == "固定"

    # 重置分界点为自动
    fit.reset_current_splits()
    qapp.processEvents()
    assert "splits" not in fit.overrides.get(0, {})
    assert fit.lb_split_mode.text() == "自动检测"

    # 4. 自定义 CDC：非法提示 + 合法拟合 + 记住最近自定义电路
    fit.cb_template.setCurrentIndex(fit.cb_template.findData("custom"))
    assert not fit.custom_box.isHidden()

    fit.cb_custom_cdc.setEditText("R(XR)")
    qapp.processEvents()
    assert "未知元件 X" in fit.lb_custom_status.text()
    assert fit.tbl_params.rowCount() == 0

    fit.cb_custom_cdc.setEditText("R(QR)(Q[RWo])")
    qapp.processEvents()
    assert "合法" in fit.lb_custom_status.text()
    assert fit.tbl_params.rowCount() == 10
    fit.fit_current()
    wait(qapp, idle(fit))
    assert fit.results[0] is not None and fit.results[0].status != "失败"
    assert "R(QR)(Q[RWo])" in fit._recent_custom

    # 5. 深色 / 浅色主题切换不报错
    win.toggle_theme()
    qapp.processEvents()
    win.toggle_theme()
    qapp.processEvents()


def test_fit_page_batch_trend_and_export(win, qapp, tmp_path):
    fit = win.fit_page
    win.show_page("fit")

    folder = tmp_path / "batch_data"
    folder.mkdir()
    freq = np.logspace(5, -1, 51)
    for k in range(1, 5):
        _write_synthetic_three_col(
            folder / f"spec_{k}.txt",
            "R(QR)",
            {"R1": 4.0, "CPE1-T": 2e-5, "CPE1-P": 0.85, "R2": 30.0 + 10.0 * k},
            freq,
            seed=710 + k,
        )

    assert fit.load_from_paths([folder]) == 4
    fit.cb_template.setCurrentIndex(fit.cb_template.findData("single_arc"))

    fit.fit_batch_or_stop()
    wait(qapp, idle(fit))
    assert all(r is not None and r.status == "成功" for r in fit.results)
    assert "完成 4/4 条" in fit.banner.label.text()

    # 趋势页应出现 Rs / Rct 勾选框，点击趋势点可跳转对应谱
    assert "Rct" in fit._trend_checks
    fit._on_trend_point_clicked(2)
    assert fit._current_pos == 2 and fit.tabs.currentIndex() == 0

    # 导出 ZIP（含 Origin 脚本）
    out_zip = tmp_path / "batch_out_EIS拟合.zip"
    fit.sw_origin.setChecked(True)
    fit.export_zip(out_zip)
    wait(qapp, idle(fit))
    assert out_zip.is_file() and "导出完成" in fit.banner.label.text()
    names = set(zipfile.ZipFile(out_zip).namelist())
    assert any(n.endswith("/参数汇总.xlsx") for n in names)
    assert any(n.endswith("/参数汇总.txt") for n in names)
    assert any(n.endswith("/trend/参数趋势.png") for n in names)
    assert any(n.endswith("/origin/EIS_Fit_Origin.py") for n in names)


def test_eis_page_send_to_fit_linkage(win, qapp, tmp_path):
    xlsx = make_eis_excel(tmp_path / "insitu_link.xlsx", n_freq=25)
    eis, fit = win.eis_page, win.fit_page
    win.show_page("eis")
    assert eis.bt_send_fit.text() == "拆分并送入拟合"
    assert eis.bt_send.text() == "拆分并送入 DRT 页面"

    eis.ed_in.setText(str(xlsx))
    eis.run_send_fit()
    wait(qapp, idle(eis))

    assert win.current == "fit"
    assert len(fit.spectra) == 14
    assert fit.tbl_spectra.rowCount() == 14
    assert "来自原位 EIS 分段" in fit.link_banner.label.text()
    assert "共载入 14 条谱" in fit.link_banner.label.text()

    # 点“← 返回 EIS 分段”跳回原位 EIS 页
    fit.link_banner.actions.itemAt(0).widget().click()
    assert win.current == "eis"


def test_export_settings_and_plot_mask_match_fit(win, qapp, tmp_path):
    """拟合后改设置不重拟合：谱图仍用结果的 mask，导出“设置”表按实际拟合设置写并提示不一致。"""
    import io
    import pandas as pd

    fit = win.fit_page
    win.show_page("fit")

    freq = np.logspace(5, -2, 65)
    p_true = {
        "R1": 3.0, "CPE1-T": 5e-6, "CPE1-P": 0.88, "R2": 22.0,
        "CPE2-T": 6e-4, "CPE2-P": 0.83, "R3": 55.0,
        "Wo1-R": 35.0, "Wo1-T": 4.0, "Wo1-P": 0.48,
    }
    txt = _write_synthetic_three_col(tmp_path / "mismatch_demo.txt", "R(QR)(Q(RWo))", p_true, freq, seed=801)
    assert fit.load_from_paths([txt]) == 1

    fit.cb_template.setCurrentIndex(fit.cb_template.findData("double_wo"))
    fit.cb_weight.setCurrentIndex(fit.cb_weight.findData("modulus"))
    fit.ed_fmin.setText("")
    fit.ed_fmax.setText("")
    fit.sw_excl_ind.setChecked(True)

    fit.fit_current()
    wait(qapp, idle(fit))
    res = fit.results[0]
    assert res is not None and res.status != "失败"
    assert res.f_range is None and res.exclude_inductive is True
    assert fit.count_setting_mismatches() == 0

    # 手动调整（splits/init/fixed）本身不算设置不一致
    fit.overrides[0] = {"splits": [20]}
    assert fit.count_setting_mismatches() == 0
    fit.overrides.clear()

    # 切到“自动识别”时，double_wo 也算一致
    fit.cb_template.setCurrentIndex(fit.cb_template.findData("auto"))
    assert fit.count_setting_mismatches() == 0

    # 改权重、频率下限、模板但不重新拟合
    fit.cb_weight.setCurrentIndex(fit.cb_weight.findData("unit"))
    fit.ed_fmin.setText("1")
    fit.ed_fmin.editingFinished.emit()
    fit.cb_template.setCurrentIndex(fit.cb_template.findData("single_arc"))
    qapp.processEvents()

    assert fit.count_setting_mismatches() == 1
    assert int(fit.spec_plot._mask.sum()) == res.n_used

    out_zip = tmp_path / "mismatch_out_EIS拟合.zip"
    fit.export_zip(out_zip)
    wait(qapp, idle(fit))
    assert "有 1 条结果是用和当前界面不同的设置拟合的" in fit.banner.label.text()

    with zipfile.ZipFile(out_zip) as zf:
        xl_name = next(n for n in zf.namelist() if n.endswith("/参数汇总.xlsx"))
        df_set = pd.read_excel(io.BytesIO(zf.read(xl_name)), sheet_name="设置")
    kv = dict(zip(df_set["项目"], df_set["值"]))
    assert kv["电路"] == "双弧 + 有限扩散 R(QR)(Q(RWo))"
    assert kv["权重"] == "模值加权（modulus）"
    assert kv["频率范围"] == "全部"
    assert kv["排除高频感抗点"] == "是（排除高频感抗点）"


def test_batch_stop_clears_stale_results(win, qapp, tmp_path, monkeypatch):
    """批量拟合中途停止后，没跑到的谱清为 None，导出只包含已完成的那几条。"""
    import io
    import pandas as pd
    import ecsuite.ui.pages.fit_page as fit_page_mod

    fit = win.fit_page
    win.show_page("fit")

    folder = tmp_path / "batch_stop_data"
    folder.mkdir()
    freq = np.logspace(5, -1, 41)
    files = []
    for k in range(1, 5):
        files.append(
            _write_synthetic_three_col(
                folder / f"s_{k}.txt",
                "R(QR)",
                {"R1": 4.0, "CPE1-T": 2e-5, "CPE1-P": 0.85, "R2": 30.0 + 5.0 * k},
                freq,
                seed=820 + k,
            )
        )
    assert fit.load_from_paths([folder]) == 4
    fit.cb_template.setCurrentIndex(fit.cb_template.findData("single_arc"))

    # 先完整批量拟合一轮
    fit.fit_batch_or_stop()
    wait(qapp, idle(fit))
    assert all(r is not None for r in fit.results)

    # 换模板后再批量，模拟只跑完前 2 条就停止
    orig_run_batch = fit_page_mod.run_batch

    def partial_run_batch(spectra, circuit, settings=None, overrides=None, log=print, progress=None, should_stop=None):
        return orig_run_batch(
            spectra[:2], circuit, settings=settings, overrides=overrides,
            log=log, progress=progress, should_stop=should_stop,
        )

    monkeypatch.setattr(fit_page_mod, "run_batch", partial_run_batch)
    fit.cb_template.setCurrentIndex(fit.cb_template.findData("single_wo"))
    fit.fit_batch_or_stop()
    wait(qapp, idle(fit))

    assert fit.results[0] is not None and fit.results[1] is not None
    assert fit.results[2] is None and fit.results[3] is None
    assert fit.tbl_spectra.item(2, 3).text() == "—"
    assert fit.tbl_spectra.item(3, 3).text() == "—"
    assert "已中途停止。完成 2/4 条" in fit.banner.label.text()
    assert "其余 2 条没有拟合" in fit.banner.label.text()

    out_zip = tmp_path / "partial_EIS拟合.zip"
    fit.export_zip(out_zip)
    wait(qapp, idle(fit))
    with zipfile.ZipFile(out_zip) as zf:
        xl_name = next(n for n in zf.namelist() if n.endswith("/参数汇总.xlsx"))
        df_param = pd.read_excel(io.BytesIO(zf.read(xl_name)), sheet_name="参数")
    assert len(df_param) == 2


def test_multi_file_import_and_append_numbering(win, qapp, tmp_path):
    """一次导入多个文件时按 1..N 编号，追加时接在已有最大序号后，导出序号列一致。"""
    import io
    import pandas as pd

    fit = win.fit_page
    win.show_page("fit")

    freq = np.logspace(5, -1, 41)
    paths = [
        _write_synthetic_three_col(
            tmp_path / f"multi_{k}.txt",
            "R(QR)",
            {"R1": 4.0, "CPE1-T": 2e-5, "CPE1-P": 0.85, "R2": 20.0 + 5.0 * k},
            freq,
            seed=840 + k,
        )
        for k in range(1, 6)
    ]

    assert fit.load_from_paths(paths[:3], append=False) == 3
    assert [s.index for s in fit.spectra] == [1, 2, 3]
    assert [fit.tbl_spectra.item(i, 0).text() for i in range(3)] == ["1", "2", "3"]

    assert fit.load_from_paths(paths[3:], append=True) == 2
    assert [s.index for s in fit.spectra] == [1, 2, 3, 4, 5]
    assert [fit.tbl_spectra.item(i, 0).text() for i in range(5)] == ["1", "2", "3", "4", "5"]

    fit.cb_template.setCurrentIndex(fit.cb_template.findData("single_arc"))
    fit.fit_batch_or_stop()
    wait(qapp, idle(fit))

    out_zip = tmp_path / "multi_num_EIS拟合.zip"
    fit.export_zip(out_zip)
    wait(qapp, idle(fit))
    with zipfile.ZipFile(out_zip) as zf:
        xl_name = next(n for n in zf.namelist() if n.endswith("/参数汇总.xlsx"))
        df_param = pd.read_excel(io.BytesIO(zf.read(xl_name)), sheet_name="参数")
    assert list(df_param["序号"]) == [1, 2, 3, 4, 5]
