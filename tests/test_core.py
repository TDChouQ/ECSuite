# -*- coding: utf-8 -*-
import io
import json
import os
import tempfile
import zipfile
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from conftest import make_eis_excel, make_cv_excel, write_spectra, eis_voltages
from ecsuite.core import cv, diffusion, eis_split, pipeline
from ecsuite.core.drt_options import DRTParams


def zip_dict(path):
    with zipfile.ZipFile(path) as zf:
        return {n: zf.read(n) for n in zf.namelist()}


# ------------------------------------------------------------------ EIS 分段
@pytest.mark.parametrize("neg_header", [False, True])
@pytest.mark.parametrize("opts", [
    dict(only_three=False),
    dict(only_three=True),
    dict(only_three=True, enable_freq_filter=False),
    dict(only_three=True, enable_no_freq_neg_zim=False, freq_threshold=1.0),
    dict(only_three=True, initial_count=0),
    dict(only_three=False, initial_count=3),
])
def test_split_zip_identical_to_original(tmp_path, old_ectools, neg_header, opts):
    xlsx = make_eis_excel(tmp_path / "insitu.xlsx", neg_zim_header=neg_header)
    old_zip, new_zip = tmp_path / "old.zip", tmp_path / "new.zip"
    old_log, new_log = [], []
    n_old = old_ectools.split_and_zip(xlsx, old_zip, log_fn=old_log.append, **opts)
    n_new = eis_split.split_and_zip(xlsx, new_zip, log_fn=new_log.append, **opts)
    assert n_old == n_new > 0
    assert old_log == new_log
    a, b = zip_dict(old_zip), zip_dict(new_zip)
    assert list(a) == list(b)
    assert a == b


def test_split_groups_and_names(tmp_path):
    xlsx = make_eis_excel(tmp_path / "insitu.xlsx")
    segs = eis_split.collect_segments(xlsx, 2, lambda *_: None)
    assert [s.group for s in segs] == ["initial"] * 2 + ["charge"] * 6 + ["discharge"] * 6
    assert [s.index for s in segs] == list(range(1, 15))
    assert np.allclose([s.voltage for s in segs], eis_voltages(), atol=2e-4)
    assert segs[1].fname.endswith("_1")           # 同组同电位的第二个文件加后缀


def test_split_no_segments(tmp_path):
    p = tmp_path / "empty.xlsx"
    pd.DataFrame([["a", 1], ["b", 2]]).to_excel(p, header=False, index=False)
    out = tmp_path / "o.zip"
    assert eis_split.split_and_zip(p, out, log_fn=lambda *_: None) == 0
    assert not out.exists()


# ------------------------------------------------------------------ 联动导出
@pytest.mark.parametrize("neg_header", [False, True])
def test_export_for_drt(tmp_path, neg_header):
    xlsx = make_eis_excel(tmp_path / "insitu.xlsx", neg_zim_header=neg_header)
    segs = eis_split.collect_segments(xlsx, 2, lambda *_: None)
    info = eis_split.export_for_drt(segs, tmp_path / "drt_in", log_fn=lambda *_: None)
    assert info["count"] == 14 and info["by_group"] == dict(initial=2, charge=6, discharge=6)
    assert info["zim_sign"] == "keep"          # 两种表头经规整后都是物理符号
    man = eis_split.read_manifest(tmp_path / "drt_in")
    files = [it["file"] for it in man["items"]]
    assert files == sorted(files, key=lambda f: int(os.path.basename(f)[:3]))
    assert files[2] == "charge/003_charge_3.2000V.txt"
    for it in man["items"]:
        d = np.loadtxt(tmp_path / "drt_in" / it["file"])
        assert d.shape == (31, 3) and (d[:, 2] < 0).all() and d[0, 0] == 1e5


def test_zim_sign_detection_and_flip(tmp_path):
    assert eis_split.detect_zim_sign([np.array([-1.0, -2, -3, 0.1])]) == "keep"
    assert eis_split.detect_zim_sign([np.array([1.0, 2, 3, -0.1])]) == "flip"
    assert eis_split.detect_zim_sign([]) == "keep"
    # 表头写的是 Zim 但数值其实是 -Z''（全为正）：自动判断应取反
    xlsx = make_eis_excel(tmp_path / "pos.xlsx")
    segs = eis_split.collect_segments(xlsx, 2, lambda *_: None)
    for s in segs:
        s.data["Zim"] = -s.data["Zim"]
    auto = eis_split.export_for_drt(segs, tmp_path / "a", log_fn=lambda *_: None)
    keep = eis_split.export_for_drt(segs, tmp_path / "k", zim_sign="keep", log_fn=lambda *_: None)
    flip = eis_split.export_for_drt(segs, tmp_path / "f", zim_sign="flip", log_fn=lambda *_: None)
    assert (auto["zim_sign"], keep["zim_sign"], flip["zim_sign"]) == ("flip", "keep", "flip")
    rel = "charge/003_charge_3.2000V.txt"
    assert (np.loadtxt(tmp_path / "a" / rel)[:, 2] < 0).all()
    assert (np.loadtxt(tmp_path / "k" / rel)[:, 2] > 0).all()
    assert np.allclose(np.loadtxt(tmp_path / "a" / rel), np.loadtxt(tmp_path / "f" / rel))


def test_export_for_drt_freq_min(tmp_path):
    xlsx = make_eis_excel(tmp_path / "insitu.xlsx")
    segs = eis_split.collect_segments(xlsx, 2, lambda *_: None)
    eis_split.export_for_drt(segs, tmp_path / "d", freq_min=1.0, log_fn=lambda *_: None)
    d = np.loadtxt(tmp_path / "d" / "initial" / "001_initial_3.0012V.txt")
    assert d[:, 0].min() >= 1.0 and len(d) < 31


# ------------------------------------------------------------------ CV
@pytest.mark.parametrize("figs", [True, False])
def test_cv_identical_to_original(tmp_path, old_ectools, figs):
    import matplotlib
    xlsx = make_cv_excel(tmp_path / "cv.xlsx")
    old_dir, new_dir = tmp_path / "old", tmp_path / "new"
    with matplotlib.rc_context(old_ectools._rc_at_import):
        old_ectools.parse_one_excel(xlsx, old_dir, make_figures=figs)
    cv.parse_one_excel(xlsx, new_dir, make_figures=figs)
    rel = lambda d: sorted(str(p.relative_to(d)) for p in d.rglob("*") if p.is_file())
    assert rel(old_dir) == rel(new_dir)
    for i in range(1, 5):
        assert (old_dir / "datas" / f"Segment{i}.txt").read_bytes() == \
               (new_dir / "datas" / f"Segment{i}.txt").read_bytes()
    pd.testing.assert_frame_equal(pd.read_excel(old_dir / cv.EXTREMA_NAME),
                                  pd.read_excel(new_dir / cv.EXTREMA_NAME))
    if figs:        # 图片像素一致
        from matplotlib.image import imread
        a, b = imread(old_dir / "figures" / "Segment2.png"), imread(new_dir / "figures" / "Segment2.png")
        assert a.shape == b.shape and np.abs(a - b).max() < 1e-6


def test_cv_zip_and_extract(tmp_path):
    xlsx = make_cv_excel(tmp_path / "cv.xlsx")
    res = cv.export_cv_zip(xlsx, tmp_path / "out", make_figures=False, log=lambda *_: None)
    names = set(zip_dict(res["zip_path"]))
    assert names == {f"datas/Segment{i}.txt" for i in range(1, 5)} | {cv.EXTREMA_NAME}
    assert res["segments"] == 4 and Path(res["zip_path"]).name == "cv.zip"
    p = cv.extract_extrema(res["zip_path"])
    assert list(pd.read_excel(p).columns) == list(diffusion.REQUIRED_COLS)


def test_cv_no_segment(tmp_path):
    p = tmp_path / "x.xlsx"
    pd.DataFrame([["a", "1"]]).to_excel(p, header=False, index=False)
    with pytest.raises(ValueError, match="未在文件"):
        cv.parse_one_excel(p, tmp_path / "w")


# ------------------------------------------------------------------ 扩散系数
def test_diffusion(tmp_path):
    n, A, C, D = 1.0, 1.13, 1e-3, 3.2e-11
    v = np.array([0.1, 0.2, 0.5, 1.0]) * 1e-3
    k = diffusion.CONST * n ** 1.5 * A * C * np.sqrt(D)
    p = tmp_path / "segment_extrema.xlsx"
    pd.DataFrame({"Segment": [1, 2, 3, 4], "Max_Pos_I(A)": k * np.sqrt(v) + 1e-6,
                  "Min_Neg_I(A)": -0.5 * k * np.sqrt(v)}).to_excel(p, index=False)
    res = diffusion.calc_diffusion(p, "0.0001 0.0002  0.0005 0.001", "1 2 3 4", "1", "1.13", "1e-3")
    assert res.pos.D == pytest.approx(D, rel=1e-9) and res.neg.D == pytest.approx(D / 4, rel=1e-9)
    assert res.pos.intercept == pytest.approx(1e-6, rel=1e-6)
    assert "D_pos = 3.2000e-11 cm²/s" in res.text()
    diffusion.save_fit_figure(res, tmp_path / "fit.png")
    assert (tmp_path / "fit.png").stat().st_size > 10000
    for args, msg in [(("1 2", "1", "1", "1", "1"), "长度不一致"), (("1", "1", "1", "1", "1"), "至少需要两个"),
                      (("1 2", "1 9", "1", "1", "1"), "找不到 Segment = 9"),
                      (("1 2", "1 2", "x", "1", "1"), "必须为数字"), (("1 2", "1 2", "1", "0", "1"), "必须为正数"),
                      (("a b", "1 2", "1", "1", "1"), "无法解析")]:
        with pytest.raises(diffusion.InputError, match=msg):
            diffusion.calc_diffusion(p, *args)


# ------------------------------------------------------------------ DRT
@pytest.fixture(scope="module")
def drt_core():
    from ecsuite.core import drt_core
    return drt_core


@pytest.mark.parametrize("params", [DRTParams(), DRTParams(induct_idx=2, param_select="GCV")])
def test_drt_flat_identical_to_original(tmp_path, drt_core, old_drt_core, params):
    folder = write_spectra(tmp_path / "data", n=2, L=2e-7)
    old_zip, new_zip = str(tmp_path / "old.zip"), str(tmp_path / "new.zip")
    old_drt_core.process_folder(str(folder), old_zip, params, log=lambda *_: None)
    drt_core.process_folder(str(folder), new_zip, params, log=lambda *_: None)
    a, b = zip_dict(old_zip), zip_dict(new_zip)
    assert sorted(a) == sorted(b)
    for name in a:
        if name.endswith("_DRT.txt") or name.endswith(".png"):
            assert a[name] == b[name], name


def test_drt_recursive_and_summary(tmp_path, drt_core):
    xlsx = make_eis_excel(tmp_path / "insitu.xlsx", n_freq=25)
    segs = eis_split.collect_segments(xlsx, 2, lambda *_: None)[:7]
    eis_split.export_for_drt(segs, tmp_path / "in", log_fn=lambda *_: None)
    assert len(drt_core.list_input_files(str(tmp_path / "in"), (".txt", ".csv"), recursive=True)) == 7
    assert drt_core.list_input_files(str(tmp_path / "in"), (".txt", ".csv")) == []      # summary.csv 不算数据
    assert len(drt_core.list_input_files(str(tmp_path / "in"), (".txt",), True, ["charge"])) == 5
    out = str(tmp_path / "r.zip")
    res = drt_core.process_folder(str(tmp_path / "in"), out, DRTParams(), log=lambda *_: None,
                                  recursive=True, insitu_summary=True, include_raw=True)
    assert len(res["ok"]) == 7 and not res["failed"]
    names = set(zip_dict(out))
    root = "in_DRT/"
    for need in ["data_out/charge/003_charge_3.2000V_DRT.txt", "figures/initial/001_initial_3.0012V_DRT.png",
                 "data/charge/003_charge_3.2000V.txt", "summary/DRT_all.xlsx", "summary/DRT_all.txt",
                 "summary/DRT_overlay_all.png", "summary/DRT_overlay_charge.png", "summary/DRT_map.png",
                 "summary/Nyquist_overlay_all.png", "parameters.txt"]:
        assert root + need in names, need
    with zipfile.ZipFile(out) as zf:
        zf.extract(root + "summary/DRT_all.xlsx", tmp_path)
        one = np.loadtxt(zf.open(root + "data_out/charge/003_charge_3.2000V_DRT.txt"))
    table = pd.read_excel(tmp_path / root / "summary/DRT_all.xlsx")
    assert table.shape[1] == 8 and table.columns[3] == "#3 charge 3.2000V"
    assert np.allclose(table["tau (s)"], one[:, 0], rtol=1e-6)
    assert np.allclose(table["#3 charge 3.2000V"], one[:, 1], rtol=1e-6, atol=1e-12)


def test_common_grid_interpolates(drt_core):
    t1, t2 = np.logspace(-5, 1, 50), np.logspace(-4, 2, 40)
    recs = [dict(tau=t1, gamma=np.ones(50)), dict(tau=t2, gamma=2 * np.ones(40))]
    tau, G, interp = drt_core._common_grid(recs)
    assert interp and G.shape == (2, 50) and tau[0] == pytest.approx(1e-5) and tau[-1] == pytest.approx(1e2)
    assert np.isnan(G[0, -1]) and np.isnan(G[1, 0]) and np.nanmax(G[0]) == 1 and np.nanmin(G[1]) == 2


# ------------------------------------------------------------------ 一键流程
def our_temp_dirs():
    """本程序建的临时目录（只看自己的前缀，系统里其他程序建的不算）。"""
    return {d for d in os.listdir(tempfile.gettempdir()) if d.startswith(("ecsuite_", "drt_", "cv_split_"))}


def test_pipeline(tmp_path, drt_core):
    xlsx = make_eis_excel(tmp_path / "insitu.xlsx", n_freq=25)
    before = our_temp_dirs()
    prog = []
    opts = pipeline.SplitOptions(only_three=True, initial_count=2)
    out = pipeline.default_pipeline_zip(xlsx)
    res = pipeline.run_split_and_drt(xlsx, out, opts, DRTParams(), log=lambda *_: None,
                                     progress=lambda d, t: prog.append((d, t)), drt_core=drt_core)
    assert Path(out).name == "insitu_EIS分段+DRT.zip" and res["count"] == 14 and len(res["ok"]) == 14
    assert prog[0] == (0, 1) and prog[-1] == (15, 15)
    names = set(zip_dict(out))
    root = "insitu_EIS分段+DRT/"
    # 01 与单独分段的 ZIP 内容相同
    ref = tmp_path / "ref.zip"
    eis_split.split_and_zip(xlsx, ref, log_fn=lambda *_: None, only_three=True)
    assert {root + "01_EIS分段/" + n for n in zip_dict(ref)} <= names
    assert root + "02_DRT输入/drt_manifest.json" in names
    assert root + "03_DRT/summary/DRT_map.png" in names
    assert root + "03_DRT/data_out/discharge/014_discharge_3.2000V_DRT.txt" in names
    assert our_temp_dirs() - before == set()      # 临时目录已清理


def test_pipeline_cancel(tmp_path, drt_core):
    xlsx = make_eis_excel(tmp_path / "insitu.xlsx", n_freq=25)
    before = our_temp_dirs()
    done = []
    out = str(tmp_path / "c.zip")
    res = pipeline.run_split_and_drt(xlsx, out, pipeline.SplitOptions(), DRTParams(), log=lambda *_: None,
                                     progress=lambda d, t: done.append(d),
                                     should_stop=lambda: len(done) >= 4, drt_core=drt_core)
    assert res["stopped"] and 0 < len(res["ok"]) < 14 and os.path.exists(out)
    assert our_temp_dirs() - before == set()


def test_split_to_drt_input(tmp_path):
    xlsx = make_eis_excel(tmp_path / "insitu.xlsx")
    r = pipeline.split_to_drt_input(xlsx, tmp_path / "out", pipeline.SplitOptions(), log=lambda *_: None)
    assert Path(r["drt_dir"]).name == "insitu_DRT输入" and Path(r["zip_path"]).name == "insitu_eis_txt.zip"
    assert r["count"] == 14
    # 再跑一次会覆盖自己生成的文件夹；不是本程序生成的同名文件夹不会被删除
    pipeline.split_to_drt_input(xlsx, tmp_path / "out", pipeline.SplitOptions(), log=lambda *_: None,
                                segments=r["segments"])
    other = tmp_path / "out2" / "insitu_DRT输入"
    other.mkdir(parents=True); (other / "mine.txt").write_text("x")
    with pytest.raises(FileExistsError):
        pipeline.split_to_drt_input(xlsx, tmp_path / "out2", pipeline.SplitOptions(), log=lambda *_: None)
    assert (other / "mine.txt").exists()


# ------------------------------------------------------------------ Origin 导出
class FakeOrigin:
    """模拟 originpro 的接口，检查建表、画图的调用是否正确（不需要真的 Origin）。"""
    oext = False

    class Obj:
        def __init__(self, owner): self.owner = owner
        def LT_execute(self, cmd):
            self.owner.lt.append(cmd)
            if cmd.startswith("plotvm"):
                self.owner.root.plotvm(cmd)
            return True
        def SetNumProp(self, name, value): self.owner.props[name] = value
        def DoMethod(self, name, arg): self.owner.lt.append(name)

    class Sheet:
        def __init__(self, root, book, name):
            self.root, self.book, self.name, self.cols, self.data = root, book, name, 0, {}
        def get_book(self): return self.book
        def lt_range(self, full=True): return f"[{self.book.name}]{self.name}"
        def from_list(self, col, data, lname="", units="", comments="", axis=""):
            assert 0 <= col < self.cols and axis in ("", "X", "Y", "N")
            self.data[col] = dict(data=list(data), lname=lname, units=units, comments=comments, axis=axis)

    class Book:
        def __init__(self, root, name):
            self.root, self.name, self.sheets, self.lt, self.props = root, name, [], [], {}
            self.obj = FakeOrigin.Obj(self)
        def add_sheet(self, name="", active=True):
            s = FakeOrigin.Sheet(self.root, self, name); self.sheets.append(s); return s
        def __iter__(self): return iter(self.sheets)

    class Plot:
        def __init__(self, layer, spec): self.layer, self.spec, self.color, self.cmds, self.zlevels = layer, spec, None, [], None
        def index(self): return self.layer.plots.index(self)
        def set_cmd(self, *a): self.cmds += a

    class Axis:
        title = None

    class Layer:
        def __init__(self, page):
            self.page, self.root, self.plots, self.axes, self.props, self.lt = page, page.root, [], {}, {}, page.lt
            self.xscale, self.xlim, self.ylim = "linear", None, None
            self.obj = FakeOrigin.Obj(self)
        def add_plot(self, wks, coly=-1, colx=-1, type="?"):
            if type not in ("?", "l", "s", "y", "c", "contour"):   # 与 originpro.graph 的 plottypes 一致
                raise KeyError(type)
            p = FakeOrigin.Plot(self, (wks.name, colx, coly, type)); self.plots.append(p); return p
        def plot_list(self): return self.plots
        def rescale(self): pass
        def set_xlim(self, begin=None, end=None, step=None): self.xlim = (begin, end, step)
        def set_ylim(self, begin=None, end=None, step=None): self.ylim = (begin, end, step)
        def axis(self, a): return self.axes.setdefault(a, FakeOrigin.Axis())

    class Page:
        def __init__(self, root, name):
            self.root, self.name, self.lname, self.lt, self.props = root, name, name, [], {}
            self.layers = [FakeOrigin.Layer(self)]
            self.obj = FakeOrigin.Obj(self)
        def __getitem__(self, i): return self.layers[i]
        def add_layer(self, type=0):
            self.layers.append(FakeOrigin.Layer(self)); return self.layers[-1]

    def __init__(self): self.books, self.graphs = [], []
    @staticmethod
    def ocolor(c): return c
    def new_sheet(self, type="w", lname=""):
        b = FakeOrigin.Book(self, lname); self.books.append(b); return b.add_sheet("Sheet1")
    def new_graph(self, lname="", template=""):
        g = FakeOrigin.Page(self, lname); g.template = template; self.graphs.append(g); return g
    def pages(self, type_=""): return list(self.graphs)
    def plotvm(self, cmd):
        """plotvm：画进已有图的第 2 层（色标），或新建一张热图。"""
        import re
        m = re.search(r"ogl:=\[(.+?)\]2!", cmd)
        if m:
            g = next(g for g in self.graphs if g.name == m.group(1))
            g.layers[1].plots.append(FakeOrigin.Plot(g.layers[1], "colorbar"))
        else:
            g = self.new_graph(lname=f"Graph{len(self.graphs) + 1}", template="heatmap")
            g.layers[0].plots.append(FakeOrigin.Plot(g.layers[0], "heatmap"))


def test_origin_build_project():
    import json
    from ecsuite.core import origin_export
    from matplotlib import colormaps, colors
    assert origin_export.VIRIDIS[0] == colors.to_hex(colormaps["viridis"](0.0))          # 与 PNG 用的是同一套颜色
    assert origin_export.VIRIDIS[-1] == colors.to_hex(colormaps["viridis"](1.0)) and origin_export.viridis(0.5) == "#20928c"
    tau = np.logspace(-4, 1, 20)
    recs = [dict(index=i, group=g, voltage=v, file=f"{g}/{i}.txt", z_re=np.arange(5.0), z_im=-np.arange(5.0))
            for i, (g, v) in enumerate([("initial", 3.0), ("charge", 3.5), ("charge", 4.0), ("discharge", 3.2)], 1)]
    G = np.arange(80.0).reshape(4, 20); G[0, -2] = np.nan
    data = origin_export.pack_data(recs, tau, G)
    assert data["spectra"][0]["gamma"][-2] is None
    data = json.loads(json.dumps(data))                         # 能写成 JSON 再读回
    op = FakeOrigin()
    made = origin_export.build_project(op, data)
    assert made["warnings"] == []
    assert made["graphs"] == ["DRT_all", "DRT_initial", "DRT_charge", "DRT_discharge", "DRT_map", "DRT_map_log", "Nyquist"]
    assert made["books"] == ["DRT", "Nyquist", "DRT_aux", "DRT_map", "DRT_map_log"]
    books = {b.name: b for b in op.books}
    drt = books["DRT"]
    assert [s.name for s in drt.sheets] == ["all", "initial", "charge", "discharge"]
    sh = drt.sheets[0]
    assert sh.cols == 5 and sh.data[0]["axis"] == "X" and sh.data[2]["lname"] == "#2 charge 3.5000V"
    assert np.isnan(sh.data[1]["data"][-2]) and sh.data[2]["data"][0] == 20.0 and sh.data[2]["comments"] == ""
    assert drt.sheets[2].cols == 3 and drt.sheets[2].data[2]["lname"] == "#3 charge 4.0000V"
    ny = books["Nyquist"].sheets[0]
    assert ny.cols == 8 and ny.data[1]["data"] == [0.0, 1.0, 2.0, 3.0, 4.0] and ny.data[1]["comments"] == "#1 initial 3.0000V"
    graphs = {g.lname: g for g in op.graphs}
    # 全部谱：按测量顺序着色（第一条最深、最后一条最亮），对数横轴，右侧色标
    g = graphs["DRT_all"]; main = g[0]
    assert [p.spec for p in main.plots] == [("all", 0, i, "l") for i in range(1, 5)]
    assert [p.color for p in main.plots][0] == origin_export.VIRIDIS[0] and main.plots[-1].color == origin_export.VIRIDIS[-1]
    assert main.xscale == "log10" and main.xlim == (pytest.approx(1e-4), pytest.approx(10.0), None)
    assert main.ylim == (0, pytest.approx(1.1 * 79), None) and main.axes["x"].title == "τ / s"
    assert len(g.layers) == 2 and g[1].plots[0].spec == "colorbar" and g[1].ylim == (1.0, 4.0, None)
    assert any("label -yr Sequence #" in c for c in g.lt) and any("label -r legend" in c for c in g.lt)
    # 分组：按电位着色；只有一条谱的分组不画色标
    c = graphs["DRT_charge"]
    assert [p.color for p in c[0].plots] == [origin_export.VIRIDIS[0], origin_export.VIRIDIS[-1]] and c[1].ylim == (3.5, 4.0, None)
    assert any("label -yr E / V" in x for x in c.lt) and len(graphs["DRT_initial"].layers) == 1
    # 二维图：没有数据的格子填低于色标下限的数并显示为灰色；纵轴第一条谱在上
    m = graphs["DRT_map"]; ml = graphs["DRT_map_log"]
    assert m.template == "heatmap" and m[0].ylim == (4.5, 0.5, 1) and m[0].xscale == "log10"
    assert m[0].props["plot1.cmap.colorBelow"] == "#D9DCE1" and m[0].props["plot1.cmap.color64"] == origin_export.VIRIDIS[-1]
    msheet = books["DRT_map"].sheets[0]
    assert msheet.cols == 5 and msheet.data[1]["data"][0] == 1.0 and msheet.data[1]["data"][-1] == pytest.approx(-0.79)
    lsheet = books["DRT_map_log"].sheets[0]
    assert lsheet.data[1]["data"][1] == pytest.approx(0.079) and lsheet.data[2]["data"][1] == 20.0 and lsheet.data[1]["data"][-1] == pytest.approx(0.0079)
    assert ml[0].plots[0].zlevels["levels"][0] == pytest.approx(0.079) and ml[0].plots[0].zlevels["levels"][-1] == pytest.approx(79)
    assert sum("draw -n gb" in x for x in m.lt) == 2 and any("label -a" in x and "discharge" in x for x in m.lt)
    assert any("layer.y.label.dataset$=DRT_aux_A" in x for x in m.lt)
    n = graphs["Nyquist"]
    assert n[0].plots[1].spec == ("Nyquist", 2, 3, "y") and len(n.layers) == 2


def test_origin_script_package(tmp_path, drt_core, monkeypatch):
    """打开“输出 Origin 脚本”：压缩包里多一个 origin 文件夹；脚本自带数据，在（模拟的）Origin 里能直接跑。"""
    import sys, types
    folder = write_spectra(tmp_path / "data", n=3)
    logs = []
    out = tmp_path / "o.zip"
    res = drt_core.process_folder(str(folder), str(out), DRTParams(), log=logs.append, origin=True)
    assert len(res["ok"]) == 3 and any("已输出 Origin 脚本" in l for l in logs)
    files = zip_dict(out)
    script = files["data_DRT/origin/DRT_Origin.py"].decode("utf-8")
    assert "data_DRT/origin/如何在Origin里生成图表.txt" in files
    assert "run -pyf" in files["data_DRT/origin/如何在Origin里生成图表.txt"].decode("utf-8-sig")
    assert "@@DATA@@" not in script and "import numpy" not in script and "ecsuite" not in script.split("DATA_JSON")[1]
    compile(script, "DRT_Origin.py", "exec")
    # 不打开开关时不输出
    drt_core.process_folder(str(folder), str(tmp_path / "p.zip"), DRTParams(), log=lambda *_: None)
    assert not any("origin/" in n for n in zip_dict(tmp_path / "p.zip"))
    # 在模拟的 Origin 里执行脚本：只依赖 originpro，建出同样的工作簿和图，数值与 DRT 结果一致
    fake = FakeOrigin()
    mod = types.ModuleType("originpro")
    for name in ("new_sheet", "new_graph", "pages", "ocolor"):
        setattr(mod, name, getattr(fake, name))
    monkeypatch.setitem(sys.modules, "originpro", mod)
    ns = {"__name__": "__main__"}
    exec(compile(script, "DRT_Origin.py", "exec"), ns)
    made = ns["RESULT"]
    assert made["warnings"] == [] and made["graphs"] == ["DRT_all", "DRT_map", "DRT_map_log", "Nyquist"]
    sheet = fake.books[0].sheets[0]
    one = np.loadtxt(io.BytesIO(files["data_DRT/data_out/0.2000_DRT.txt"]))
    assert sheet.data[2]["lname"] == "#2 0.2000V"
    assert np.allclose(sheet.data[0]["data"], one[:, 0], rtol=1e-7) and np.allclose(sheet.data[2]["data"], one[:, 1], rtol=1e-7, atol=1e-12)


def test_origin_template_is_importable_without_running():
    from ecsuite.core import origin_script
    assert origin_script.DATA_JSON is None and not hasattr(origin_script, "RESULT")
