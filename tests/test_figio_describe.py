# -*- coding: utf-8 -*-
"""论文图（core/figio.py）、右键菜单（ui/figure_menu.py）和方法说明（core/describe.py）。全部用合成数据。"""
import io
import re
import zipfile

import numpy as np
import pytest
from matplotlib.backends.backend_agg import FigureCanvasAgg
from matplotlib.figure import Figure
from PIL import Image

from ecsuite.core import describe, figio
from ecsuite.core.cycler import plots
from ecsuite.core.cycler.analysis import CellSettings
from ecsuite.core.cycler.project import AnalysisOptions, analyze
from ecsuite.core.eisfit.circuit import Spectrum
from ecsuite.core.eisfit.fit import fit_spectrum
from test_cycler import Builder, add_cycle
from test_eis_check import F, cell as eis_cell, noisy


@pytest.fixture(autouse=True)
def _reset():
    yield
    figio.set_paper_formats(())


def make_fig(size=(7.5, 5)):
    f = Figure(figsize=size, dpi=100)
    FigureCanvasAgg(f)
    return f


def cyc(name="样品 A", n=4):
    b = Builder()
    for s in np.linspace(0, 0.01, n):
        add_cycle(b, 0.35, 0.34, shift=s, n=300)
    c = b.cell(name)
    opts = AnalysisOptions(cycles_text="1,3")
    return analyze(c, CellSettings.from_cell(c), opts), opts


# ------------------------------------------------------------------ 论文图
def test_paper_figure_keeps_data_and_original():
    r, _ = cyc()
    f = make_fig(); plots.draw_curves(f, [r])
    before = (tuple(f.get_size_inches()), [ln.get_linewidth() for ln in f.axes[0].lines], f.axes[0].xaxis.label.get_fontsize())
    new = figio.paper_figure(f, "single")
    assert new.get_size_inches()[0] * 2.54 == pytest.approx(8.5)
    for a, b in zip(f.axes[0].lines, new.axes[0].lines):
        assert np.array_equal(a.get_xydata(), b.get_xydata())
    assert f.axes[0].get_xlim() == new.axes[0].get_xlim() and f.axes[0].get_ylim() == new.axes[0].get_ylim()
    assert before == (tuple(f.get_size_inches()), [ln.get_linewidth() for ln in f.axes[0].lines], f.axes[0].xaxis.label.get_fontsize())
    assert new.axes[0].xaxis.label.get_fontsize() == figio.SIZE_LABEL
    assert all(t.get_fontsize() == figio.SIZE_SMALL for t in new.axes[0].get_legend().get_texts())


def test_nothing_outside_the_page():
    """换成单栏后，坐标轴标题和图例都在图里面。"""
    r, _ = cyc("名字比较长的样品-再生-500℃")
    r2, _ = cyc("另一个名字也比较长的样品")
    for draw, size in ((lambda f: plots.draw_cycling(f, [r, r2]), (7.5, 5)), (lambda f: plots.draw_peaks(f, r), (9, 4.2)),
                       (lambda f: plots.draw_heatmap(f, r), (10, 4.4))):
        f = make_fig(size); draw(f)
        for w in ("single", "double"):
            new = figio.paper_figure(f, w)
            box = new.get_tightbbox(new.canvas.get_renderer())
            width, height = new.get_size_inches()
            assert box.x0 > -0.03 and box.y0 > -0.03 and box.x1 < width + 0.03 and box.y1 < height + 0.03, (w, box)


def test_width_suggestion():
    r, _ = cyc()
    f = make_fig(); plots.draw_cycling(f, [r]); assert figio.default_width(f) == "single"      # 双 y 轴算一幅
    f = make_fig(); plots.draw_peaks(f, r); assert figio.default_width(f) == "double"


def test_save_formats_and_png_size(tmp_path):
    r, _ = cyc()
    f = make_fig(); plots.draw_dqdv(f, [r])
    for ext, head in (("png", b"\x89PNG"), ("pdf", b"%PDF"), ("svg", b"<?xml"), ("tif", b"II")):
        p = figio.save_paper(f, tmp_path / f"a.{ext}", "single")
        assert open(p, "rb").read(5).startswith(head)
    assert b"/FontFile2" in (tmp_path / "a.pdf").read_bytes()              # TrueType 字体，不是 Type 3
    im = Image.open(io.BytesIO(figio.paper_png(f, "single")))
    assert im.width / im.info["dpi"][0] * 2.54 == pytest.approx(8.5, abs=0.05)


def test_aux_marks_and_legend_entry_removed():
    f = make_fig(); ax = f.add_subplot(111)
    ax.plot([0, 1], [0, 1], label="数据"); ax.scatter([0.5], [0.5], label="分界点", gid=figio.AUX); ax.legend()
    new = figio.paper_figure(f)
    assert len(new.axes[0].collections) == 0
    assert [t.get_text() for t in new.axes[0].get_legend().get_texts()] == ["数据"]
    assert len(ax.collections) == 1


def test_batch_export_adds_paper_figures_only_when_asked(tmp_path):
    from ecsuite.core.cycler.export import export_cycler
    r, opts = cyc()

    def names():
        z = export_cycler([r], tmp_path / "o.zip", opts, origin=False, log=lambda *_: None, title="t")
        with zipfile.ZipFile(z) as zf:
            return {n.split("/", 1)[1]: zf.read(n) for n in zf.namelist()}
    plain = names()
    assert not [n for n in plain if "论文图" in n]
    figio.set_paper_formats(["pdf", "svg", "bmp"])
    assert figio.paper_formats() == ("pdf", "svg")
    extra = names()
    pngs = [n for n in plain if n.endswith(".png")]
    assert {n[:-4] + f"_论文图.{e}" for n in pngs for e in ("pdf", "svg")} == set(extra) - set(plain)
    assert all(plain[n] == extra[n] for n in pngs)                        # 原来的 PNG 不变


# ------------------------------------------------------------------ 右键菜单
def test_menu_copies_light_figure_in_dark_mode(qapp, tmp_path):
    from PyQt5 import QtCore, QtWidgets
    from ecsuite.ui import figure_menu, theme
    from ecsuite.ui.fit_plot import SpectrumPlotCanvas
    s = Spectrum(name="s", freq=F, z=noisy(eis_cell(20, 50), 0.003, 1))
    res = fit_spectrum(s, "double_wo")
    old = theme.current()["name"]
    try:
        theme.set_current("dark")
        cv = SpectrumPlotCanvas(); cv.set_data(s, res)
        said = []
        menu = figure_menu.FigureMenu(QtCore.QSettings(str(tmp_path / "s.ini"), QtCore.QSettings.IniFormat), said.append)
        assert [a.text() for a in menu.build(cv).actions() if a.text()] == [
            "复制图片（单栏 8.5 cm）", "复制图片（双栏 17 cm）", "保存图片（单栏 8.5 cm）…", "保存图片（双栏 17 cm）…"]
        menu.copy(cv, "double")
        img = QtWidgets.QApplication.clipboard().image()
        assert img.width() == pytest.approx(17 / 2.54 * 600, abs=2) and "已复制" in said[-1]
        assert img.pixelColor(2, 2).name() == "#ffffff"
        assert theme.current()["name"] == "dark" and cv.fig.patch.get_facecolor()[0] < 0.5      # 屏幕上还是深色
        p = menu.save(cv, "double", str(tmp_path / "x.svg"))
        assert (tmp_path / "x.svg").stat().st_size > 1000 and p.endswith("x.svg")
    finally:
        theme.set_current(old)


# ------------------------------------------------------------------ 方法说明
def _numbers_ok(text):
    assert "【中文】" in text and "【English】" in text
    assert "None" not in text and "nan" not in text.lower().split() and "{" not in text
    cited = {int(x) for m in re.findall(r"\[([\d,]+)\]", text.split("【参考文献】")[0]) for x in m.split(",")}
    listed = {int(x) for x in re.findall(r"^\[(\d+)\] ", text, flags=re.M)}
    assert cited == listed


def test_cycler_text_follows_settings():
    r, opts = cyc()
    t = describe.cycler([r], opts)
    _numbers_ok(t)
    assert "5 mV" in t and "窗口 7 点，2 阶" in t and "GITT" not in t.split("【需要")[0]
    opts.dqdv.dv_mV, opts.dqdv.smooth_window = 2.5, 1
    t = describe.cycler([r], opts)
    assert "2.5 mV" in t and "没有平滑" in t and "Savitzky" not in t


def test_eis_text_follows_results():
    sp = [Spectrum(name=f"s{i}", freq=F, z=noisy(eis_cell(20, 50), 0.003, i), index=i + 1) for i in range(2)]
    rs = [fit_spectrum(sp[0], "double_wo"), fit_spectrum(sp[1], "single_wo", weighting="unit")]
    t = describe.eis_fit(sp, rs)
    _numbers_ok(t)
    assert "R(QR)(Q(RWo))（1 条）" in t and "R(Q(RWo))（1 条）" in t and "模值加权" in t and "不加权" in t
    assert "Hsu" in t and "Kramers" not in t
    from ecsuite.core.eis_check import kk_check
    t = describe.eis_fit(sp, rs, kk=[kk_check(s.freq, s.z) for s in sp])
    _numbers_ok(t)
    assert "2 条谱中有 0 条" in t and "2%" in t


def test_drt_text_custom_and_auto_lambda():
    from ecsuite.core.drt_options import DRTParams
    a = describe.drt(DRTParams(lambda_reg=2e-3), "9.9", 3, (0.01, 1e5))
    b = describe.drt(DRTParams(param_select="GCV", tau_grid="1/f", derivative="2nd order"), "9.9", 3, (0.01, 1e5))
    for t in (a, b):
        _numbers_ok(t)
        assert "9.9" in t and "0.01 Hz–100 kHz" in t
    assert "λ = 0.002" in a and "一阶" in a and "Maradesa" not in a
    assert "GCV" in b and "二阶" in b and "Maradesa" in b and "τ = 1/f" in b


def test_kinetics_text_hides_unusable_capacitive_share():
    from ecsuite.core import cv_kinetics as K
    from test_cv_kinetics import make
    r = K.analyze(make(0.6, 0.1, 0.2))
    t = describe.cv_kinetics(r)
    _numbers_ok(t)
    assert "0.1、0.2、0.5、1 mV/s" in t and "k₁v" in t
    r.quality = "bad"
    t = describe.cv_kinetics(r)
    _numbers_ok(t)
    assert "k₁v" not in t and "不可引用" in t


def test_arrhenius_text_and_sheet(tmp_path):
    import pandas as pd
    from ecsuite.core import arrhenius as A
    t_c = np.array([15, 25, 35, 45.0])
    q = A.fit_arrhenius(t_c, 20 * np.exp(50e3 / A.GAS * (1 / (t_c + 273.15) - 1 / 298.15)), "Rct", "T/R")
    t = describe.arrhenius([q])
    _numbers_ok(t)
    assert "ln(T/R)" in t and "15、25、35、45" in t
    out = A.export(str(tmp_path / "e.xlsx"), [q])
    assert "ln(T/R)" in "".join(map(str, pd.read_excel(out[0], sheet_name="方法说明").iloc[:, 0]))


# ------------------------------------------------------------------ 每个文件固定颜色
def _line_colors(ax):
    from matplotlib.colors import to_hex
    return [to_hex(ln.get_color()).upper() for ln in ax.lines]


def test_file_color_is_the_same_in_every_view():
    a, _ = cyc("甲"); b, _ = cyc("乙")
    a.settings.color, b.settings.color = "#00A087", "#7E6148"
    f = make_fig(); plots.draw_cycling(f, [a, b])
    assert set(_line_colors(f.axes[0])) == {"#00A087", "#7E6148"}
    f = make_fig(); plots.draw_cycling(f, [b]); assert set(_line_colors(f.axes[0])) == {"#7E6148"}     # 只勾一个也不变
    f = make_fig(); plots.draw_rate(f, [b]); assert _line_colors(f.axes[0])[0] == "#7E6148"
    # 多个文件、每个两圈：第一圈是文件的颜色，后面的圈更浅
    f = make_fig(); plots.draw_curves(f, [a, b])
    cols = _line_colors(f.axes[0])
    assert "#00A087" in cols and "#7E6148" in cols and len(set(cols)) == 4
    # 单个文件仍按圈数用渐变色
    f = make_fig(); plots.draw_curves(f, [a]); assert "#00A087" not in _line_colors(f.axes[0])


def test_file_colors_fill_blanks_without_repeating():
    rs = [cyc(n)[0] for n in "甲乙丙"]
    rs[2].settings.color = plots.PALETTE[0]
    assert plots.file_colors(rs) == [plots.PALETTE[1], plots.PALETTE[2], plots.PALETTE[0]]
    assert rs[0].settings.color == ""                                     # 不改传进来的设置
    assert plots.next_color(plots.PALETTE) == plots.PALETTE[0]            # 8 种用完从头再来


def test_origin_data_carries_the_color():
    from ecsuite.core.cycler.export import pack_origin_data
    a, _ = cyc("甲"); b, _ = cyc("乙")
    b.settings.color = "#7E6148"
    assert [f["color"] for f in pack_origin_data([a, b])["files"]] == [plots.PALETTE[0], "#7E6148"]


def test_nyquist_blank_trimmed_but_zoom_kept():
    f = make_fig((6, 6)); ax = f.add_subplot(111); ax.set_aspect("equal", adjustable="datalim")
    x = np.linspace(0, 100, 50); ax.plot(x, 20 * np.sin(x / 32)); f.canvas.draw()
    lo, hi = figio.paper_figure(f).axes[0].get_ylim()
    assert lo > -5 and hi < 25                                            # 原图为了等比例，纵轴有 100 左右
    ax.set_adjustable("box"); ax.set_xlim(10, 20); ax.set_ylim(3, 13); ax.set_adjustable("datalim")
    f.canvas.draw()
    new = figio.paper_figure(f).axes[0]
    assert new.get_xlim() == pytest.approx(ax.get_xlim()) and new.get_ylim() == pytest.approx(ax.get_ylim())


def test_superscript_font_is_arial(tmp_path):
    r, _ = cyc()
    f = make_fig(); plots.draw_curves(f, [r])
    assert all(t.get_math_fontfamily() == "custom" for t in [figio.paper_figure(f).axes[0].xaxis.label])
