# -*- coding: utf-8 -*-
"""选圈与热图（core/cv_map.py、Origin 脚本、CV 页卡片）测试。全部使用合成数据。"""
import json
import time
import zipfile

import numpy as np
import pandas as pd
import pytest
from PyQt5 import QtCore
from PyQt5.QtCore import Qt

from ecsuite.core import cv, cv_map, cv_origin_script, origin_export
from test_core import FakeOrigin

RATES = [0.1, 0.2, 0.5, 1.0]


def loop_ei(rate, k=1, n=150, lo=2.5, hi=4.2):
    """一圈正极 CV：先氧化后还原，峰电流随 √v 增大，峰位随扫速移动；k 是第几圈（电流略有不同）。"""
    up, dn = np.linspace(lo, hi, n), np.linspace(hi, lo, n)[1:]
    s = np.sqrt(rate)
    a = 1e-3 * s * (1 + 0.05 * k)
    return np.r_[up, dn], np.r_[a * np.exp(-((up - 3.45 - 0.15 * s) / 0.08) ** 2),
                               -0.8 * a * np.exp(-((dn - 3.40 + 0.15 * s) / 0.08) ** 2)]


def write_donghua(path, counts, rates=RATES):
    """东华 txt：Segment1 是一小段（开路电位到起始电位），之后每个扫速 counts 圈。"""
    segs = [(np.linspace(3.1, 2.5, 20), np.full(20, 1e-7))]
    segs += [loop_ei(r, k) for r, n in zip(rates, counts) for k in range(1, n + 1)]
    lines = []
    for n, (e, i) in enumerate(segs, 1):
        lines += [f"Segment{n}(循环伏安法(Multiple CV))", "E(V),I(A)"] + [f"{a:.5f},{b:.6e}" for a, b in zip(e, i)]
    path.write_bytes(("\r\n".join(lines) + "\r\n").encode("utf-8"))
    return path


def write_chi(path, rate, n_loops=2):
    e, i = zip(*[loop_ei(rate, k) for k in range(1, n_loops + 1)])
    e = np.concatenate([e[0]] + [x[1:] for x in e[1:]])
    i = np.concatenate([i[0]] + [x[1:] for x in i[1:]])
    lines = ["May 13, 2025   18:04:26", "Cyclic Voltammetry", "Instrument Model:  CHI660E", "", "Init E (V) = 2.5",
             "High E (V) = 4.2", "Low E (V) = 2.5", "Init P/N = P", f"Scan Rate (V/s) = {rate / 1000:g}",
             f"Segment = {2 * n_loops}", "Sample Interval (V) = 0.001", "", "Potential/V, Current/A", ""]
    lines += [f"{a:.4f}, {b:.6e}" for a, b in zip(e, i)]
    path.write_bytes(("\r\n".join(lines) + "\r\n").encode("utf-8"))
    return path


def quiet(*_a):
    pass


@pytest.fixture()
def loops(tmp_path):
    lps = cv_map.load_loops(write_donghua(tmp_path / "dh.txt", [3, 2, 2, 2]), log=quiet)
    assert cv_map.assign_rates(lps, RATES, [3, 2, 2, 2]) == []
    return lps


# ------------------------------------------------------------------ 读取与选圈
def test_loops_and_rates(loops):
    assert [lp.seg for lp in loops] == list(range(1, 11))
    assert [lp.complete for lp in loops] == [False] + [True] * 9
    assert [lp.rate for lp in loops] == [None, 0.1, 0.1, 0.1, 0.2, 0.2, 0.5, 0.5, 1.0, 1.0]
    assert [cv_map.loop_number(loops, lp) for lp in loops] == [None, 1, 2, 3, 1, 2, 1, 2, 1, 2]


@pytest.mark.parametrize("which, segs, n_notes", [("last", [4, 6, 8, 10], 0), ("first", [2, 5, 7, 9], 0),
                                                  (2, [3, 6, 8, 10], 0), (3, [4, 6, 8, 10], 3)])
def test_pick(loops, which, segs, n_notes):
    notes = cv_map.pick(loops, which)
    assert [lp.seg for lp in loops if lp.selected] == segs and len(notes) == n_notes
    assert cv_map.diffusion_lists(loops) == dict(v_text="0.0001 0.0002 0.0005 0.001", seg_text=" ".join(map(str, segs)))


def test_segment_numbers_match_cv_export(tmp_path, loops):
    """热图和扩散系数页用的 Segment 编号必须和 CV 分段导出的 segment_extrema.xlsx 一致。"""
    info = cv.export_cv_zip(tmp_path / "dh.txt", tmp_path, False, quiet)
    ext = pd.read_excel(cv.extract_extrema(info["zip_path"]))
    assert np.allclose(ext["Max_Pos_I(A)"], [lp.i_max for lp in loops], rtol=1e-6)
    # 辰华：多个文件乱序传入，也按扫速排好，编号和合并导出一致
    files = [write_chi(tmp_path / f"c{r:g}.txt", r) for r in (0.5, 0.1, 1.0, 0.2)]
    chi = cv_map.load_loops(files, log=quiet)
    assert [lp.rate for lp in chi] == [r for r in RATES for _ in range(2)] and all(lp.complete for lp in chi)
    info = cv.export_chi_cv_multi_zip(files, tmp_path, False, quiet)
    ext = pd.read_excel(cv.extract_extrema(info["zip_path"]))
    assert np.allclose(ext["Max_Pos_I(A)"], [lp.i_max for lp in chi], rtol=1e-6)
    cv_map.pick(chi, "last")
    lists = cv_map.diffusion_lists(chi)
    assert (lists["v_text"], lists["seg_text"]) == (info["diffusion_v"], info["diffusion_seg"])


def test_errors_and_notes(loops, tmp_path):
    E = cv_map.SelectError
    assert "9 圈完整" in cv_map.assign_rates(loops, RATES, 2)[0]
    assert loops[-1].rate is None
    for rates, counts, text in (([], 3, "扫速要填"), ([0.1, 0.1], 3, "重复"), ([0.1, -1], 3, "大于 0"),
                                ([0.1, 0.2], [1, 2, 3], "3 个"), ([0.1], 0, "至少是 1")):
        with pytest.raises(E, match=text):
            cv_map.assign_rates(loops, rates, counts)
    cv_map.assign_rates(loops, RATES, [3, 2, 2, 2])
    with pytest.raises(E, match="还没有选圈"):
        cv_map.chosen(loops)
    with pytest.raises(E, match="没有这些 Segment：99"):
        cv_map.select_segments(loops, [2, 99])
    cv_map.select_segments(loops, [1, 4])
    with pytest.raises(E, match="还没有填扫速"):
        cv_map.build_map(loops)
    cv_map.select_segments(loops, [4])
    with pytest.raises(E, match="至少需要两个"):
        cv_map.build_map(loops)
    cv_map.select_segments(loops, [3, 4, 6])
    m = cv_map.build_map(loops)
    assert m["segs"] == [4, 6] and len(m["curves"]) == 3 and "选了 2 圈" in m["notes"][0]
    with pytest.raises(E, match="只支持辰华"):
        cv_map.load_loops([tmp_path / "dh.txt", tmp_path / "dh.txt"], log=quiet)


# ------------------------------------------------------------------ 热图数据
def test_build_map_layout(loops):
    cv_map.pick(loops, "last")
    m = cv_map.build_map(loops)
    z, e, n = m["z"], m["e"], cv_map.N_HALF
    assert z.shape == (2 * n + cv_map.N_GAP, cv_map.N_E) and np.isnan(z[n:n + cv_map.N_GAP]).all()
    oxi, red = z[:n], z[n + cv_map.N_GAP:]
    # 下半是氧化（正峰），上半是还原（负峰）；每一半从下往上扫速增大，最上面一行就是最高扫速的实测曲线
    assert oxi.max() > 0.9 and red.min() < -0.7 and abs(red.max()) < 0.01
    ei, ii = loop_ei(1.0, 2)
    assert np.allclose(oxi[-1], np.interp(e, ei[:150], ii[:150]) * 1000, atol=2e-3)
    assert np.allclose(red[-1], np.interp(e, ei[149:][::-1], ii[149:][::-1]) * 1000, atol=2e-3)
    ei, ii = loop_ei(0.1, 3)
    assert np.allclose(oxi[0], np.interp(e, ei[:150], ii[:150]) * 1000, atol=2e-3)
    assert m["vmax"] >= np.nanmax(np.abs(z)) and [t[1] for t in m["ticks"]].count("1") == 2
    s = cv_map.strength(z)
    assert np.nanmin(s) == 0 and np.isclose(np.nanmax(s[n + cv_map.N_GAP:]), -red.min())


def test_anode_loop_starting_with_reduction(tmp_path):
    """负极半电池先还原后氧化，起点在高电位：两支仍然分得对。"""
    lps = []
    for n, r in enumerate((0.1, 1.0), 1):
        e, i = loop_ei(r, lo=0.01, hi=2.0)
        lps.append(cv_map.Loop(n, "a", np.r_[e[149:], e[:149]], np.r_[i[149:], i[:149]] + 1e-6, rate=r, complete=True, selected=True))
    m = cv_map.build_map(lps)
    for kind, lo in (("anodic", True), ("cathodic", False)):
        e, cur = m["branches"][kind]
        want_e, want_i = loop_ei(1.0, lo=0.01, hi=2.0)
        sl = slice(0, 150) if lo else slice(149, None)
        o = np.argsort(want_e[sl])
        assert np.allclose(cur[-1][3:-3], np.interp(e, want_e[sl][o], (want_i[sl][o] + 1e-6) * 1000)[3:-3], atol=5e-3)


# ------------------------------------------------------------------ 导出与 Origin 脚本
def test_export_and_origin_script(loops, tmp_path):
    cv_map.select_segments(loops, [3, 4, 6, 8, 10])
    res = cv_map.export_cv_map(loops, tmp_path / "out", "样品 A", log=quiet)
    assert res["segs"] == [4, 6, 8, 10] and res["zip_path"].endswith("样品 A_CV热图.zip")
    with zipfile.ZipFile(res["zip_path"]) as zf:
        zf.extractall(tmp_path / "x")
    assert (tmp_path / "x/CV_map.png").stat().st_size > 10000
    book = pd.read_excel(tmp_path / "x/CV_map.xlsx", sheet_name=None)
    assert list(book) == ["选中的圈", "曲线", "氧化 I(mA)", "还原 I(mA)"]
    assert list(book["选中的圈"]["用于热图"]) == ["否", "是", "是", "是", "是"]
    assert list(book["氧化 I(mA)"].columns) == ["E (V)", "0.1 mV/s", "0.2 mV/s", "0.5 mV/s", "1 mV/s"]
    script = (tmp_path / "x/origin/CV_Origin.py").read_text(encoding="utf-8")
    compile(script, "CV_Origin.py", "exec")

    data = json.loads(json.dumps(cv_map.pack_origin(cv_map.build_map(loops))))
    op = FakeOrigin()
    made = cv_origin_script.build_project(op, data)
    assert made["warnings"] == [] and made["graphs"] == ["CV_curves", "CV_map", "CV_map_rainbow"]
    books = {b.name: b for b in op.books}
    assert books["CV_curves"].sheets[0].cols == 10
    rows = len(data["pos"])
    for name, vmin in (("CV_map", -data["vmax"]), ("CV_map_rainbow", 0.0)):
        sh = books[name].sheets[0]
        assert sh.cols == rows + 2 and sh.data[1]["data"][0] == 0.0
        assert max(sh.data[cv_map.N_HALF + 1]["data"][1:]) < vmin                 # 两半之间留白
        g = next(g for g in op.graphs if g.lname == name)
        assert g[0].plots[0].zlevels["levels"][0] == vmin and g[0].props["plot1.cmap.color64"] == g[0].props["plot1.cmap.colorAbove"]
    labels = books["CV_map_ticks"].sheets[0].data[0]["data"]
    assert labels[0] == "0.1" and labels[rows - 1] == "1" and labels[cv_map.N_HALF] == " "


def test_origin_template_does_not_run_on_import():
    assert cv_origin_script.DATA_JSON is None and not hasattr(cv_origin_script, "RESULT")
    assert "DATA_JSON = None  # @@DATA@@" in origin_export.__loader__.get_data(cv_origin_script.__file__).decode("utf-8")


# ------------------------------------------------------------------ 界面
@pytest.fixture()
def win(qapp, tmp_path, monkeypatch):
    from ecsuite.ui.main_window import MainWindow
    from ecsuite.ui.widgets import Msg
    monkeypatch.delenv("ECSUITE_INSTRUMENT", raising=False)
    Msg.silent, Msg.history, Msg.ask_answer = True, [], True
    s = QtCore.QSettings(str(tmp_path / "settings.ini"), QtCore.QSettings.IniFormat)
    w = MainWindow(s, instrument="donghua")
    w.resize(1100, 900)
    w.show()
    wait(qapp, lambda: w.drt_page.core is not None)
    yield w
    w.close()


def wait(app, cond, timeout=90):
    t0 = time.time()
    while not cond():
        app.processEvents()
        time.sleep(0.01)
        assert time.time() - t0 < timeout, "等待超时"
    app.processEvents()


def test_ui_pick_export_and_diffusion(win, qapp, tmp_path):
    from ecsuite.ui import cv_loops as L
    page, card = win.cv_page, win.cv_page.loop_card
    win.show_page("cv")
    idle = lambda: not card.is_running() and not (page.worker and page.worker.isRunning())
    page.sw_figs.setChecked(False)
    page.ed_xlsx.setText(str(write_donghua(tmp_path / "dh.txt", [3, 2, 2, 2])))
    card.ed_rates.setText("0.1 0.2，0.5, 1")
    card.ed_counts.setText("3 2 2 2")
    assert not card.bt_export.isEnabled()
    card.load(); wait(qapp, idle)
    assert card.table.rowCount() == 10 and card.bt_export.isEnabled() and card.plot.isVisible()
    picked = lambda: [lp.seg for lp in card.loops if lp.selected]
    assert picked() == [4, 6, 8, 10]
    assert not card.table.item(0, L.C_CHECK).flags() & Qt.ItemIsUserCheckable        # 不完整的圈不能勾
    # 手动改：0.1 mV/s 换成第 2 圈
    card.table.item(3, L.C_CHECK).setCheckState(Qt.Unchecked); qapp.processEvents()
    card.table.item(2, L.C_CHECK).setCheckState(Qt.Checked); qapp.processEvents()
    assert picked() == [3, 6, 8, 10]
    # 改扫速：非法输入恢复原值
    card.table.item(9, L.C_RATE).setText("abc"); qapp.processEvents()
    assert card.table.item(9, L.C_RATE).text() == "1" and "不是数字" in card.lb_note.text()
    card.table.item(9, L.C_RATE).setText("0.8"); qapp.processEvents()
    assert card.loops[9].rate == 0.8 and card.table.item(9, L.C_NO).text() == "1"
    card.export(); wait(qapp, idle)
    assert (tmp_path / "dh_CV热图.zip").exists() and "热图已导出" in page.banner.label.text()
    # CV 分段导出后送到扩散系数页：用手动选的圈
    page.run(); wait(qapp, idle)
    page._to_diffusion()
    diff = win.diff_page
    assert (diff.ed_v.text(), diff.ed_seg.text()) == ("0.0001 0.0002 0.0005 0.0008", "3 6 8 10")
    assert "你选的那一圈" in diff.banner.label.text()
    # 文件检查不通过时只提示，不启动读取
    from ecsuite.ui.widgets import Msg
    bad = tmp_path / "bad.txt"
    bad.write_text("not data", encoding="utf-8")
    for text in ("", str(tmp_path / "none.txt"), str(bad)):
        page.ed_xlsx.setText(text); Msg.history.clear(); card.worker = None
        card.load()
        assert card.worker is None and len(Msg.history) == 1
    # 换文件后清空
    page.ed_xlsx.setText(str(write_chi(tmp_path / "c.txt", 0.2)))
    assert card.loops == [] and card.table.rowCount() == 0 and not card.bt_export.isEnabled()
    page.last_diffusion_info = None
    assert card.diffusion_info(page.zip_files) is None


def test_ui_chi_rates_from_files(win, qapp, tmp_path):
    page, card = win.cv_page, win.cv_page.loop_card
    win.show_page("cv")
    page.set_input_files([write_chi(tmp_path / f"c{r:g}.txt", r) for r in (0.5, 0.1, 0.2)])
    card.load(); wait(qapp, lambda: not card.is_running())
    assert win.instrument == "chi" and not card.ed_rates.isEnabled()
    assert [lp.seg for lp in card.loops if lp.selected] == [2, 4, 6] and card.bt_export.isEnabled()
    card.cb_pick.setCurrentIndex(1); card.apply()
    assert [lp.seg for lp in card.loops if lp.selected] == [1, 3, 5]
    win.toggle_theme(); qapp.processEvents()
    assert [lp.seg for lp in card.loops if lp.selected] == [1, 3, 5]


# ------------------------------------------------------------------ 命令行
def run_cli(capsys, *argv):
    from ecsuite import cli
    rc = cli.main([str(a) for a in argv])
    return rc, json.loads(capsys.readouterr().out)


def test_cli_cv_map(tmp_path, capsys):
    f = write_donghua(tmp_path / "dh.txt", [3, 2, 2, 2])
    out = tmp_path / "out"
    rc, d = run_cli(capsys, "cv-map", f, "--list")
    assert rc == 0 and len(d["result"]["loops"]) == 10 and d["outputs"] == [] and not out.exists()
    args = ("cv-map", f, "-o", out, "--rates", *RATES, "--counts", 3, 2, 2, 2)
    rc, d = run_cli(capsys, *args, "--pick", 3)
    assert rc == 0 and d["result"]["segs"] == [4, 6, 8, 10] and len(d["warnings"]) == 3
    assert d["result"]["diffusion_v"] == "0.0001 0.0002 0.0005 0.001"
    rc, d = run_cli(capsys, *args)
    assert rc == 1 and d["error"]["type"] == "OutputExists"
    rc, d = run_cli(capsys, *args, "--overwrite", "--segs", 2, 5)
    assert rc == 0 and d["result"]["segs"] == [2, 5]
    rc, d = run_cli(capsys, *args, "--overwrite", "--segs", 2)
    assert rc == 1 and "至少需要两个" in d["error"]["message"]
    for bad in (("cv-map", f, "-o", out), ("cv-map", f, "--rates", 1), (*args, "--pick", 0)):
        rc, d = run_cli(capsys, *bad)
        assert rc == 2 and not d["ok"]
    c = write_chi(tmp_path / "c.txt", 0.2)
    rc, d = run_cli(capsys, "cv-map", c, "-o", out, "--rates", 0.2)
    assert rc == 2 and "已有扫速" in d["error"]["message"]
