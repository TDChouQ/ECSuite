# -*- coding: utf-8 -*-
"""界面自动测试（离屏）：真实的后台线程 + 页面联动。"""
import os
import time
import zipfile

import numpy as np
import pandas as pd
import pytest
from PyQt5 import QtCore, QtWidgets

from conftest import make_eis_excel, make_cv_excel


def wait(app, cond, timeout=180):
    t0 = time.time()
    while not cond():
        app.processEvents()
        time.sleep(0.01)
        assert time.time() - t0 < timeout, "等待超时"
    app.processEvents()


@pytest.fixture()
def win(qapp, tmp_path):
    from ecsuite.ui.main_window import MainWindow
    from ecsuite.ui.widgets import Msg
    Msg.silent, Msg.history, Msg.ask_answer = True, [], True
    settings = QtCore.QSettings(str(tmp_path / "settings.ini"), QtCore.QSettings.IniFormat)
    w = MainWindow(settings)
    w.resize(1180, 800)
    w.show()
    wait(qapp, lambda: w.drt_page.core is not None)
    yield w
    w.close()


def idle(page):
    return lambda: not (page.worker and page.worker.isRunning())


def test_pages_and_theme(win, qapp):
    from ecsuite.ui import theme
    for key in win.PAGES:
        win.show_page(key)
        assert win.stack.currentWidget() is win.pages[key] and win.nav_button(key).isChecked()
    win.toggle_theme()
    assert theme.current()["name"] == "dark" and win.settings.value("ui/theme") == "dark"
    win.toggle_theme()
    assert theme.current()["name"] == "light"
    assert win.eis_page.bt_one.isEnabled() and win.drt_page.bt_run.text() == "开始处理"


def test_eis_split_then_send_then_drt(win, qapp, tmp_path):
    from ecsuite.ui.widgets import Msg
    xlsx = make_eis_excel(tmp_path / "insitu.xlsx", n_freq=25)
    eis, drt = win.eis_page, win.drt_page
    win.show_page("eis")
    eis.run_split()                                    # 没选文件：只提示
    assert Msg.history[-1][2] == "请先选择输入Excel文件。"
    eis.ed_in.setText(str(xlsx))
    assert eis.ed_out.path() == str(tmp_path)          # 输出文件夹自动填成 Excel 所在位置
    eis.sw_three.setChecked(True)

    eis.run_split()
    wait(qapp, idle(eis))
    assert (tmp_path / "insitu_eis_txt.zip").exists() and "拆分完成" in eis.banner.label.text()
    assert "写入：charge/3.2000.txt" in eis.log.toPlainText()

    eis.send_last()                                    # 送入 DRT：自动跳页并填好
    wait(qapp, idle(eis))
    assert win.current == "drt" and drt.ed_in.path() == str(tmp_path / "insitu_DRT输入")
    assert drt.sw_rec.isChecked() and drt.sw_sum.isChecked() and not drt.group_row.isHidden()
    assert "共 14 条谱" in drt.link_banner.label.text() and "找到 14 个数据文件" in drt.lb_count.text()
    drt.ck_groups["initial"].setChecked(False)
    drt.ck_groups["discharge"].setChecked(False)
    assert "找到 6 个数据文件" in drt.lb_count.text()

    drt._run_or_stop()
    wait(qapp, idle(drt))
    out = tmp_path / "insitu_DRT输入_DRT结果.zip"
    assert out.exists() and "成功 6 个" in drt.banner.label.text()
    names = zipfile.ZipFile(out).namelist()
    assert any(n.endswith("summary/DRT_map.png") for n in names)
    assert sum(n.endswith("_DRT.txt") for n in names) == 6 and all("/charge/" in n for n in names if n.endswith("_DRT.txt"))

    drt.ed_in.setText(str(tmp_path))                   # 换成普通文件夹：联动状态自动取消
    assert not drt.sw_rec.isChecked() and not drt.sw_sum.isChecked() and drt.group_row.isHidden()


def test_eis_split_and_send_in_one_step(win, qapp, tmp_path):
    xlsx = make_eis_excel(tmp_path / "a.xlsx", n_freq=25)
    win.show_page("eis")
    win.eis_page.ed_in.setText(str(xlsx))
    win.eis_page.run_send()
    wait(qapp, idle(win.eis_page))
    assert win.current == "drt" and (tmp_path / "a_eis_txt.zip").exists()
    assert (tmp_path / "a_DRT输入" / "drt_manifest.json").exists()
    win.drt_page.link_banner.actions.itemAt(0).widget().click()     # ← 返回 EIS 分段
    assert win.current == "eis"


def test_one_click_pipeline(win, qapp, tmp_path):
    xlsx = make_eis_excel(tmp_path / "b.xlsx", n_freq=25)
    eis = win.eis_page
    win.show_page("drt")
    win.drt_page.ed_lam.setText("0.01")                # 一键流程使用 DRT 页面当前的参数
    win.show_page("eis")
    assert "λ = 0.01" in eis.lb_params.text()
    eis.ed_in.setText(str(xlsx))
    eis.run_one_click()
    wait(qapp, lambda: eis.bt_one.text() == "停止")
    wait(qapp, idle(eis))
    out = tmp_path / "b_EIS分段+DRT.zip"
    assert out.exists() and "一键拆分 + DRT 完成" in eis.banner.label.text()
    assert eis.bt_one.text() == "一键拆分 + DRT" and eis.bt_run.isEnabled()
    with zipfile.ZipFile(out) as zf:
        params = zf.read("b_EIS分段+DRT/03_DRT/parameters.txt").decode("utf-8")
    assert "lambda_reg = 0.01" in params and "[成功 14 个]" in params
    win.drt_page.ed_lam.setText("abc")                 # 参数无效时不启动
    win.show_page("eis")
    assert "有误" in eis.lb_params.text()


def test_bad_excel_shows_error(win, qapp, tmp_path):
    p = tmp_path / "bad.xlsx"
    pd.DataFrame([["a", 1]]).to_excel(p, header=False, index=False)
    eis = win.eis_page
    eis.ed_in.setText(str(p))
    eis.run_send()
    wait(qapp, idle(eis))
    assert "没有完成" in eis.banner.label.text() and win.current != "drt"


def test_cv_to_diffusion(win, qapp, tmp_path):
    xlsx = make_cv_excel(tmp_path / "cv.xlsx")
    cv, diff = win.cv_page, win.diff_page
    win.show_page("cv")
    cv.ed_xlsx.setText(str(xlsx))
    cv.run()
    wait(qapp, idle(cv))
    assert (tmp_path / "cv.zip").exists() and "共 4 个 Segment" in cv.banner.label.text()
    cv._to_diffusion()
    assert win.current == "diffusion" and diff.ed_extrema.path().endswith("cv_segment_extrema.xlsx")
    diff.ed_v.setText("0.1 0.2 0.3 0.4"); diff.ed_seg.setText("1 2 3 4")
    diff.ed_n.setText("1"); diff.ed_A.setText("1.13"); diff.ed_C.setText("0.001")
    diff.run()
    assert "D_pos = " in diff.txt.toPlainText() and diff.canvas is not None and diff.bt_save.isEnabled()
    win.toggle_theme(); win.toggle_theme()             # 拟合图随主题重画，不报错


def test_settings_persist(qapp, tmp_path):
    from ecsuite.ui.main_window import MainWindow
    from ecsuite.ui.widgets import Msg
    Msg.silent = True
    ini = str(tmp_path / "s.ini")
    w = MainWindow(QtCore.QSettings(ini, QtCore.QSettings.IniFormat))
    w.apply_theme("dark"); w.show_page("cv")
    w.close()
    w2 = MainWindow(QtCore.QSettings(ini, QtCore.QSettings.IniFormat))
    from ecsuite.ui import theme
    assert theme.current()["name"] == "dark" and w2.current == "cv"
    w2.apply_theme("light")
    w2.close()


def test_tray_menu_and_close_to_tray(win, qapp, monkeypatch):
    from ecsuite.ui import theme
    # 托盘菜单：页面跳转、主题切换文字
    acts = {a.text(): a for a in win.tray_menu.actions() if a.text()}
    assert {"CV 分段导出", "扩散系数计算", "原位 EIS 分段", "DRT 分析", "退出 ECSuite"} <= set(acts)
    acts["DRT 分析"].trigger()
    assert win.current == "drt" and win.isVisible()
    win._sync_tray_menu()
    assert win.act_theme.text() == "切换到深色模式"
    win.act_theme.trigger()
    win._sync_tray_menu()
    assert theme.current()["name"] == "dark" and win.act_theme.text() == "切换到浅色模式"
    win.act_theme.trigger()
    # 状态文字同步到托盘提示
    win.pages["cv"].status.emit("CV 分段：处理中…")
    assert win.lb_status.text() == "CV 分段：处理中…" and win.tray.toolTip().endswith("CV 分段：处理中…")
    # 关闭到托盘：托盘可见时只隐藏窗口，不退出
    monkeypatch.setattr(win.tray, "isVisible", lambda: True)
    shown = []
    monkeypatch.setattr(win.tray, "showMessage", lambda *a: shown.append(a))
    win.act_to_tray.setEnabled(True)
    win.act_to_tray.setChecked(True)
    assert win.settings.value("ui/close_to_tray", type=bool) is True
    win.close()
    qapp.processEvents()
    assert not win.isVisible() and shown and shown[0][0] == "ECSuite 仍在运行"
    # 窗口不在前台时，任务完成会从托盘弹出通知
    win.pages["drt"].notify.emit("DRT 计算完成", "成功 3 个", True)
    assert shown[-1][:2] == ("DRT 计算完成", "成功 3 个")
    win.show_from_tray("eis")
    assert win.isVisible() and win.current == "eis"
    win.act_to_tray.setChecked(False)


def test_splash_screen(qapp):
    from ecsuite.ui.splash import SplashScreen, render_static, SIZE
    img = render_static(2.0)
    assert (img.width(), img.height()) == (SIZE[0] * 2, SIZE[1] * 2)
    s = SplashScreen(min_seconds=0.2)
    s.show()
    a0 = s._angle
    s.step("正在加载界面…")
    s.pump(0.15)
    assert s._message == "正在加载界面…" and s._angle != a0            # 加载圈在转
    w = QtWidgets.QWidget()
    s.finish(w)
    qapp.processEvents()
    assert w.isVisible() and not s.isVisible()
    w.close()
