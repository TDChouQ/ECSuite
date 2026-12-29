# -*- coding: utf-8 -*-
"""v1.12.0 界面补充测试：文件颜色、右键菜单入口、另存论文图开关、工程的保存保护、自动选电路时手动参数的含义。"""
import json
import zipfile

import numpy as np
import pytest
from PyQt5 import QtCore, QtWidgets

from ecsuite import cli
from ecsuite.core import figio
from ecsuite.core.cycler import plots
from ecsuite.ui.widgets import Msg
from test_ui_fit import _write_synthetic_three_col
from test_ui_project import _write_synthetic_cex, all_idle, make_win, wait

FREQ = np.logspace(5, -2, 60)
DOUBLE = {"R1": 3.0, "CPE1-T": 5e-6, "CPE1-P": 0.88, "R2": 22.0, "CPE2-T": 6e-4, "CPE2-P": 0.83, "R3": 55.0,
          "Wo1-R": 35.0, "Wo1-T": 4.0, "Wo1-P": 0.48}
SINGLE = {"R1": 3.0, "CPE1-T": 6e-4, "CPE1-P": 0.85, "R2": 55.0, "Wo1-R": 35.0, "Wo1-T": 4.0, "Wo1-P": 0.48}


@pytest.fixture()
def win(qapp, tmp_path):
    w = make_win(qapp, tmp_path / "s.ini", domain="battery", battery="land")
    yield w
    Msg.ask_answer = False                                  # 关窗口时不要去保存工程
    w.close()
    figio.set_paper_formats(())


def load_cells(qapp, win, tmp_path, n=2):
    ps = [_write_synthetic_cex(tmp_path / f"cell_{k}.cex", mass_g=0.0015 + k * 1e-4) for k in range(n)]
    win.cycler_page.add_paths(ps)
    wait(qapp, lambda: all_idle(win))
    return ps


def test_file_color_fixed_and_saved(qapp, win, tmp_path):
    from matplotlib.colors import to_hex
    load_cells(qapp, win, tmp_path)
    c = win.cycler_page
    assert [e["settings"].color for e in c.entries] == plots.PALETTE[:2]
    c.set_file_color(0, "#123456")
    c.entries[0]["checked"] = False
    win.show_page("cycler/cycling"); c.redraw()
    assert {to_hex(ln.get_color()).upper() for ln in c.cv_cycling.fig.axes[0].lines} == {plots.PALETTE[1].upper()}
    assert len(c._color_menu(0).actions()) == len(plots.PALETTE) + 2
    # 删掉第一个文件，第二个颜色不变
    p = tmp_path / "a.ecsproj"
    assert win.project.save_to(p)
    assert json.loads(p.read_text(encoding="utf-8"))["pages"]["cycler"]["files"][0]["settings"]["color"] == "#123456"
    c._select(0); c.remove_current(); wait(qapp, lambda: all_idle(win))
    assert c.entries[0]["settings"].color == plots.PALETTE[1]
    assert win.project.open_file(p); wait(qapp, lambda: all_idle(win))
    assert [e["result"].settings.color for e in c.entries] == ["#123456", plots.PALETTE[1]]
    # 工程里的颜色坏了：自动补一个
    d = json.loads(p.read_text(encoding="utf-8"))
    d["pages"]["cycler"]["files"][0]["settings"]["color"] = "red;"
    p.write_text(json.dumps(d), encoding="utf-8")
    assert win.project.open_file(p); wait(qapp, lambda: all_idle(win))
    assert c.entries[0]["settings"].color == plots.PALETTE[0]


def test_right_click_reaches_the_figure_menu(qapp, win, tmp_path, monkeypatch):
    load_cells(qapp, win, tmp_path, 1)
    win.show_page("cycler/cycling"); qapp.processEvents()
    canvas = win.cycler_page.cv_cycling.canvas
    monkeypatch.setattr(QtWidgets.QApplication, "widgetAt", staticmethod(lambda *_: canvas))
    seen = []
    monkeypatch.setattr(QtWidgets.QMenu, "exec_", lambda self, *_: seen.append([a.text() for a in self.actions()]))
    from PyQt5 import QtGui
    pos = QtCore.QPoint(20, 20)
    ev = QtGui.QContextMenuEvent(QtGui.QContextMenuEvent.Mouse, pos, canvas.mapToGlobal(pos))
    qapp.sendEvent(canvas, ev)
    assert len(seen) == 1 and seen[0][0].startswith("复制图片")


def test_paper_option_in_menu_is_remembered(qapp, win, tmp_path):
    def sub():
        menu = win.project.build_menu()
        m = next(a.menu() for a in menu.actions() if a.text() == "导出结果时另存论文图")
        return menu, {a.text()[:3]: a for a in m.actions() if a.isCheckable()}
    keep, acts = sub()
    assert not acts["PDF"].isChecked()
    acts["PDF"].setChecked(True)
    keep, acts = sub()
    assert figio.paper_formats() == ("pdf",) and acts["PDF"].isChecked() and not acts["SVG"].isChecked()
    acts["SVG"].setChecked(True)
    assert win.settings.value("figure/batch_formats") == "pdf,svg"
    figio.set_paper_formats(())
    w2 = make_win(qapp, tmp_path / "s.ini", domain="battery", battery="land")
    assert figio.paper_formats() == ("pdf", "svg")
    w2.close()


def test_dirty_and_save_guards(qapp, win, tmp_path):
    pr = win.project
    assert not pr.dirty()
    win.cycler_page.add_paths([_write_synthetic_cex(tmp_path / "cell.cex")])
    assert win.cycler_page._mode == "load"
    assert not pr.save_to(tmp_path / "early.ecsproj") and not (tmp_path / "early.ecsproj").exists()     # 还在读
    wait(qapp, lambda: all_idle(win))
    assert pr.dirty()
    p = tmp_path / "a.ecsproj"
    assert pr.save_to(p) and not pr.dirty()
    win.cycler_page.chk_ce.setChecked(False); win.show_page("cycler/dqdv")
    assert not pr.dirty()                                                # 只是换了看法，不算改动
    win.cycler_page.entries[0]["settings"].mass_g = 0.002
    assert pr.dirty()
    Msg.ask_answer = False
    assert not pr.open_file(p) and win.cycler_page.entries[0]["settings"].mass_g == 0.002   # 选“取消”就不动
    Msg.ask_answer = True
    assert pr.open_file(p); wait(qapp, lambda: all_idle(win) and not pr._snap_timer.isActive())
    assert win.cycler_page.entries[0]["settings"].mass_g != 0.002 and not pr.dirty()


def test_saving_with_missing_files_asks_first(qapp, win, tmp_path):
    ps = load_cells(qapp, win, tmp_path)
    p = tmp_path / "a.ecsproj"
    assert win.project.save_to(p)
    before = p.read_bytes()
    win.project.new_project(confirm=False)
    ps[1].rename(tmp_path / "moved.bin")
    Msg.ask_answer = False
    assert win.project.open_file(p); wait(qapp, lambda: all_idle(win))
    assert len(win.cycler_page.entries) == 1
    assert not win.project.save() and p.read_bytes() == before           # 先不保存：原工程还在
    assert "cell_1.cex" in Msg.history[-1][2]
    Msg.ask_answer = True
    assert win.project.save() and len(json.loads(p.read_text(encoding="utf-8"))["files"]) == 1


def test_close_offers_to_save(qapp, tmp_path):
    w = make_win(qapp, tmp_path / "s.ini", domain="battery", battery="land")
    load_cells(qapp, w, tmp_path, 1)
    p = tmp_path / "a.ecsproj"
    w.project.save_to(p)
    w.cycler_page.entries[0]["settings"].mass_g = 0.00321
    Msg.ask_answer = True
    w.close()
    assert json.loads(p.read_text(encoding="utf-8"))["pages"]["cycler"]["files"][0]["settings"]["mass_g"] == 0.00321


def test_same_name_files_are_matched_by_content(tmp_path):
    from ecsuite.core import project_file as pf
    old, new = tmp_path / "old", tmp_path / "new"
    reg = pf.FileRegistry(tmp_path / "a.ecsproj")
    for k in "ab":
        (old / k).mkdir(parents=True); (old / k / "data.txt").write_text(f"content {k}")
        reg.register(old / k / "data.txt")
    (tmp_path / "elsewhere").mkdir()
    old.rename(new)
    res = pf.resolve_files({"files": reg.files}, tmp_path / "elsewhere" / "a.ecsproj", extra_dirs=[new])
    assert [open(res.paths[f]).read() for f in ("f1", "f2")] == ["content a", "content b"] and not res.changed


# ------------------------------------------------------------------ EIS 拟合页
def _fit_row(page, pname):
    from PyQt5.QtCore import Qt
    return next(r for r in range(page.tbl_params.rowCount())
                if page.tbl_params.item(r, 0).data(Qt.UserRole) == pname)


def test_auto_keeps_displayed_circuit_when_param_is_fixed(qapp, win, tmp_path):
    from PyQt5.QtCore import Qt
    f = win.fit_page
    win.show_page("fit")
    f.load_from_paths([_write_synthetic_three_col(tmp_path / "d.txt", "R(QR)(Q(RWo))", DOUBLE, FREQ, seed=3)])
    f.cb_template.setCurrentIndex(f.cb_template.findData("auto"))
    f.fit_current(); wait(qapp, lambda: not f.is_running())
    assert f.results[0].template_key == "double_wo"
    row = _fit_row(f, "R2")                                              # 双弧里 R2 是 Rsei
    f.tbl_params.item(row, 1).setText("25")
    f.tbl_params.item(row, 2).setCheckState(Qt.Checked)
    assert f.overrides[0]["circuit"] == "double_wo"
    for run in (f.fit_current, f.fit_batch_or_stop):
        run(); wait(qapp, lambda: not f.is_running())
        r = f.results[0]
        assert r.template_key == "double_wo" and r.params["R2"] == 25 and r.aliases["R2"] == "Rsei"
        assert f._result_matches_current_settings(r)
    assert win.project.save_to(tmp_path / "f.ecsproj")
    rec = json.loads((tmp_path / "f.ecsproj").read_text(encoding="utf-8"))["pages"]["fit"]["overrides"][0]
    assert rec["circuit"] == "double_wo"
    # 换成具体模板后，不受自动模式下记的电路影响
    f.cb_template.setCurrentIndex(f.cb_template.findData("double_w"))
    assert "circuit" not in f._overrides_for_fit()[0]
    # 取消固定、清掉初值后恢复自动
    f.cb_template.setCurrentIndex(f.cb_template.findData("auto"))
    f.tbl_params.item(_fit_row(f, "R2"), 2).setCheckState(Qt.Unchecked)
    f.reguess_current(keep_fixed=False)
    assert 0 not in f.overrides


def test_fixing_rs_does_not_bind_the_circuit(qapp, win, tmp_path):
    from PyQt5.QtCore import Qt
    f = win.fit_page
    f.load_from_paths([_write_synthetic_three_col(tmp_path / "d.txt", "R(QR)(Q(RWo))", DOUBLE, FREQ, seed=3)])
    f.fit_current(); wait(qapp, lambda: not f.is_running())
    f.tbl_params.item(_fit_row(f, "R1"), 2).setCheckState(Qt.Checked)
    assert "circuit" not in f.overrides[0]


def test_trend_choices_when_circuits_differ(qapp, win, tmp_path):
    f = win.fit_page
    f.load_from_paths([
        _write_synthetic_three_col(tmp_path / "a.txt", "R(QR)(Q(RWo))", DOUBLE, FREQ, seed=3),
        _write_synthetic_three_col(tmp_path / "b.txt", "R(Q(RWo))", SINGLE, FREQ, seed=4)])
    f.fit_batch_or_stop(); wait(qapp, lambda: not f.is_running())
    assert {r.template_key for r in f.results} == {"double_wo", "single_wo"}
    names = list(f._trend_checks)
    assert names[:3] == ["Rs", "Rsei", "Rct"] and "C_eff_ct" in names and "C_eff_sei" in names
    assert not [n for n in names if n in ("R2", "R3", "CPE1-T", "CPE2-T", "C_eff1", "f_c1")]
    val = f.trend_plot._param_value
    assert val(f.results[0], "C_eff_ct") == f.results[0].derived["C_eff2"]
    assert val(f.results[1], "C_eff_ct") == f.results[1].derived["C_eff1"]


# ------------------------------------------------------------------ 命令行
def test_cli_paper(tmp_path, capsys):
    argv = ["arrhenius", "--t", "5", "15", "25", "35", "--r", "90", "48", "27", "16", "--names", "Rct", "--quiet"]
    assert cli.main([*argv, "-o", str(tmp_path / "a"), "--paper", "pdf,svg"]) == 0
    d = json.loads(capsys.readouterr().out)
    figio.set_paper_formats(())
    assert sum(o.endswith("_论文图.pdf") for o in d["outputs"]) == 1 and sum(o.endswith("_论文图.svg") for o in d["outputs"]) == 1
    assert cli.main([*argv, "-o", str(tmp_path / "b")]) == 0
    assert not [o for o in json.loads(capsys.readouterr().out)["outputs"] if "论文图" in o]
    assert cli.main([*argv, "--paper", "bmp"]) != 0
    assert "pdf" in json.loads(capsys.readouterr().out)["error"]["message"]


def test_exports_contain_method_text(qapp, win, tmp_path):
    load_cells(qapp, win, tmp_path, 1)
    from ecsuite.core.cycler.export import export_cycler
    c = win.cycler_page
    z = export_cycler([c.entries[0]["result"]], tmp_path / "o.zip", c.opts, origin=False, log=lambda *_: None)
    with zipfile.ZipFile(z) as zf:
        name = next(n for n in zf.namelist() if n.endswith("数据处理方法说明.txt"))
        assert "【中文】" in zf.read(name).decode("utf-8-sig")
