# -*- coding: utf-8 -*-
"""分几次测的原位 EIS（如先测活化 + 放电，再测充电）：合并、分组、DRT 联动。"""
import json
import zipfile
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from conftest import zarc
from ecsuite.core import chi_io, eis_split, pipeline
from ecsuite.core.eis_split import SplitSource, classify_segments_monotonic
from test_ui import idle, wait, win  # noqa: F401  （win 是 fixture）
from test_ui_v12 import _write_chi_eis_txt

quiet = lambda *_: None                                             # noqa: E731
INIT = [2.30, 2.95]
DIS = [1.9, 1.2, 0.6, 0.2, 0.05, 0.01]
CHG = [0.05, 0.2, 0.6, 1.2, 2.0]


def make_dh(path, volts, k0=0, n_freq=25):
    """东华格式；第 k 条谱的电荷转移电阻按全局序号变化，合并后能认出是哪一条。"""
    f = np.logspace(5, -1, n_freq)
    rows = []
    for k, v in enumerate(volts, 1):
        z = zarc(f, 2.5, 20 + 3 * (k0 + k), 2e-4, 40 + 5 * (k0 + k), 0.3)
        rows += [[f"Segment{k}(EIS(恒电位))", None, None, None], ["Freq(Hz)", "Zre(Ω)", "Zim(Ω)", "E(V)"]]
        rows += [[f[i], z.real[i], z.imag[i], v] for i in range(n_freq)]
    pd.DataFrame(rows).to_excel(path, header=False, index=False)
    return path


@pytest.fixture()
def parts(tmp_path):
    whole = make_dh(tmp_path / "whole.xlsx", INIT + DIS + CHG)
    a = make_dh(tmp_path / "run1.xlsx", INIT + DIS)
    b = make_dh(tmp_path / "run2.xlsx", CHG, k0=len(INIT + DIS))
    return whole, a, b


# ------------------------------------------------------------------ 分组规则
def test_one_direction_is_not_split_in_half():
    assert classify_segments_monotonic(INIT + DIS, 2) == ["initial"] * 2 + ["discharge"] * 6
    assert classify_segments_monotonic(CHG, 0) == ["charge"] * 5
    # 只剩一段时和前一段（或前一份最后的电位）比较
    assert classify_segments_monotonic([2.95, 1.9], 1) == ["initial", "discharge"]
    assert classify_segments_monotonic([0.05], 0, prev_voltage=0.01) == ["charge"]
    assert classify_segments_monotonic([0.005], 0, prev_voltage=0.01) == ["discharge"]


def test_turning_data_keeps_original_grouping():
    got = classify_segments_monotonic(INIT + DIS + CHG, 2)
    assert got == ["initial"] * 2 + ["discharge"] * 6 + ["charge"] * 5


def test_direction_can_be_forced():
    # 放电测完静置，最后一条的电位回升：自动会把它当成充电，手动指定后不会
    v = [1.0, 0.5, 0.01, 0.06]
    assert classify_segments_monotonic(v, 0) == ["discharge"] * 3 + ["charge"]
    assert classify_segments_monotonic(v, 0, direction="discharge") == ["discharge"] * 4
    assert classify_segments_monotonic(v, 1, direction="initial") == ["initial"] * 4
    with pytest.raises(ValueError):
        classify_segments_monotonic(v, 0, direction="up")


# ------------------------------------------------------------------ 合并
def test_two_runs_equal_one_run(parts):
    whole, a, b = parts
    ref = eis_split.collect_segments(whole, 2, quiet)
    log = []
    got = eis_split.collect_sources([SplitSource(str(a), 2), SplitSource(str(b), 0)], log_fn=log.append)
    assert [(s.index, s.group, s.fname, round(s.voltage, 6)) for s in got] == \
           [(s.index, s.group, s.fname, round(s.voltage, 6)) for s in ref]
    for x, y in zip(got, ref):
        np.testing.assert_array_equal(eis_split.three_col_array(x), eis_split.three_col_array(y))
    assert got[0].sheet.startswith("run1.xlsx/") and got[-1].sheet.startswith("run2.xlsx/")
    text = "\n".join(log)
    assert "第 1 份共 8 段：initial 2 / charge 0 / discharge 6" in text
    assert "第 2 份共 5 段：initial 0 / charge 5 / discharge 0" in text


def test_same_direction_in_several_files_and_duplicate_names(tmp_path):
    a = make_dh(tmp_path / "d1.xlsx", INIT + DIS[:3])
    b = make_dh(tmp_path / "d2.xlsx", [DIS[2]] + DIS[3:])            # 接着测时第一点重测了一次
    c = make_dh(tmp_path / "act.xlsx", [2.9, 2.8])
    got = eis_split.collect_sources([SplitSource(str(c), direction="initial"), SplitSource(str(a), 2),
                                     SplitSource(str(b), 0)], log_fn=quiet)
    assert [s.group for s in got] == ["initial"] * 4 + ["discharge"] * 7
    names = [(s.group, s.fname) for s in got]
    assert len(set(names)) == len(names) and ("discharge", "0.6000_1") in names
    assert [s.index for s in got] == list(range(1, 12))


def test_empty_part_is_an_error(parts, tmp_path):
    _, a, _ = parts
    bad = tmp_path / "bad.xlsx"
    pd.DataFrame([["x", 1], ["y", 2]]).to_excel(bad, header=False, index=False)
    with pytest.raises(ValueError, match="第 2 份"):
        eis_split.collect_sources([SplitSource(str(a), 2), SplitSource(str(bad))], log_fn=quiet)


def test_chi_folders(tmp_path):
    r1, r2 = tmp_path / "r1", tmp_path / "r2"
    for d, items in ((r1, [("E01_OCP", 3.0), ("E03_C3500", 3.5), ("E05_C4000", 4.0)]),
                     (r2, [("E02_D3800", 3.8), ("E04_D3500", 3.5)])):
        d.mkdir()
        for name, v in items:
            _write_chi_eis_txt(d / f"{name}.txt", init_e=v, r_ct=30)
    got = eis_split.collect_sources([SplitSource(str(r1), 0), SplitSource(str(r2), 0)], is_chi=True, log_fn=quiet)
    assert [s.group for s in got] == ["initial", "charge", "charge", "discharge", "discharge"]
    # 指定的方向和标准标签矛盾：以标签为准，并提示
    log = []
    segs = chi_io.load_chi_eis_folder(r2, 0, log.append, direction="charge")
    assert {s.group for s in segs} == {"discharge"} and any("以文件名标签为准" in x for x in log)
    # 没有标签的：按指定方向
    r3 = tmp_path / "r3"
    r3.mkdir()
    for name, v in (("a1", 3.0), ("a2", 3.2), ("a3", 3.1)):
        _write_chi_eis_txt(r3 / f"{name}.txt", init_e=v, r_ct=30)
    assert {s.group for s in chi_io.load_chi_eis_folder(r3, 0, quiet, direction="charge")} == {"charge"}


# ------------------------------------------------------------------ 流程和界面
def test_pipeline_one_click_with_two_parts(parts, tmp_path):
    from ecsuite.core.drt_options import DRTParams
    whole, a, b = parts
    opts = pipeline.SplitOptions(sources=[SplitSource(str(a), 2), SplitSource(str(b), 0)])
    out = pipeline.default_pipeline_zip(a, tmp_path, opts)
    assert Path(out).name == "run1+run2_合并2份_EIS分段+DRT.zip"
    res = pipeline.run_split_and_drt(a, out, opts, DRTParams(), log=quiet)
    assert res["count"] == 13 and len(res["ok"]) == 13
    assert res["by_group"] == {"initial": 2, "charge": 5, "discharge": 6}
    names = zipfile.ZipFile(out).namelist()
    assert all(n.startswith("run1+run2_合并2份_EIS分段+DRT/") for n in names)
    assert any(n.endswith("summary/DRT_map.png") for n in names)


def test_eis_page_two_parts(win, qapp, tmp_path, parts):  # noqa: F811
    from ecsuite.ui.widgets import Msg
    _, a, b = parts
    eis, drt, fit = win.eis_page, win.drt_page, win.fit_page
    win.show_page("eis")
    eis.ed_in.setText(str(a))
    eis.sw_multi.setChecked(True)
    assert [x["path"] for x in eis.parts.parts] == [str(a)] and eis.parts.initial_of(0) == 2
    assert eis.ed_in.isHidden() and not eis.parts_box.isHidden() and not eis.sp_init.isEnabled()
    Msg.ask_answer = False
    eis.run_split()                                                     # 只有一份：先问一句
    assert "只有 1 份" in Msg.history[-1][2] and not eis._busy()
    Msg.ask_answer = True
    assert eis.parts.add_paths([str(b), str(a)]) == ["run1.xlsx"]       # 重复的跳过
    assert eis.parts.initial_of(1) == 0 and eis.ed_out.path() == str(tmp_path)

    eis.run_split()
    wait(qapp, idle(eis))
    assert (tmp_path / "run1+run2_合并2份_eis_txt.zip").exists()
    assert "initial 2 / charge 5 / discharge 6" in eis.banner.label.text()
    eis.send_last()
    wait(qapp, idle(eis))
    d = tmp_path / "run1+run2_合并2份_DRT输入"
    assert win.current == "drt" and drt.ed_in.path() == str(d)
    assert "run1.xlsx + run2.xlsx" in drt.link_banner.label.text()
    man = json.loads((d / "drt_manifest.json").read_text(encoding="utf-8"))
    assert man["source"] == "run1.xlsx + run2.xlsx" and [it["index"] for it in man["items"]] == list(range(1, 14))

    # 拆分后把开关关掉，再送入拟合：仍用合并的那次结果和名字
    eis.sw_multi.setChecked(False)
    eis.send_last_to_fit()
    wait(qapp, idle(eis))
    assert "13 条谱" in eis.banner.label.text()
    assert fit._source_name == "run1+run2_合并2份"                       # 拟合结果的默认文件名跟着它

    # 调换先后、改方向、移除
    eis.sw_multi.setChecked(True)
    eis.parts.selectRow(1)
    eis.parts.move_current(-1)
    assert Path(eis.parts.parts[0]["path"]).name == "run2.xlsx"
    cb = eis.parts.cellWidget(0, 2)
    cb.setCurrentIndex(cb.findData("charge"))
    assert eis.options().sources[0].direction == "charge"
    eis.parts.remove_current()
    assert len(eis.parts.parts) == 1
    win.set_instrument("chi")
    assert eis.parts.parts == [] and eis.parts.mode == "dir"


# ------------------------------------------------------------------ 方法生成器：一次只测一个方向
@pytest.mark.parametrize("cell, first", [("anode", "discharge"), ("cathode", "charge")])
def test_method_generator_one_direction_per_run(tmp_path, cell, first):
    from ecsuite.core.methods import chi_macro, donghua_xml
    from ecsuite.core.methods.protocol import (CellType, InsituParams, build_insitu_steps, initial_eis_count,
                                               insitu_warnings, validate_insitu)
    base = dict(cell_type=CellType.ANODE if cell == "anode" else CellType.CATHODE, upper=2.5, lower=0.01,
                current=1e-4, folder=r"C:\chi\run")
    pts = {"discharge": [1.5, 0.8, 0.2], "charge": [0.3, 0.9, 1.6]}
    second = "charge" if first == "discharge" else "discharge"
    runs = [InsituParams(**base, **{f"{first}_points": pts[first]}),
            InsituParams(**base, **{f"{second}_points": pts[second]}, do_formation=False, n_ocp_eis=0)]
    sources = []
    for k, p in enumerate(runs):
        assert validate_insitu(p) == []
        steps = build_insitu_steps(p)
        assert chi_macro.render_insitu(steps, p).endswith("end\r\n") and donghua_xml.render_insitu_xml(steps, p)
        d = tmp_path / f"run{k + 1}"
        d.mkdir()
        for s in steps:
            if s.kind == "eis":
                _write_chi_eis_txt(d / f"{s.filename}.txt", init_e=s.target or 2.4, r_ct=30)
        sources.append(SplitSource(str(d), initial_eis_count(p)))
    assert [s.initial_count for s in sources] == [2, 0]
    segs = eis_split.collect_sources(sources, is_chi=True, log_fn=quiet)
    assert [s.group for s in segs] == ["initial"] * 2 + [first] * 3 + [second] * 3
    # 第二次不化成：提示说的是这次真正先测的方向
    word = "首个充电阶梯点高于" if second == "charge" else "首个放电阶梯点低于"
    assert any(word in w for w in insitu_warnings(runs[1]))


# ------------------------------------------------------------------ v1.6 发布前审查
def _groups(eis):
    return "".join(s.group[0] for s in eis_split.collect_sources(eis.parts.sources(), log_fn=quiet))


def test_initial_count_follows_position_not_file(win, qapp, parts):  # noqa: F811
    """A1 / B2：先加充电、再上移放电，或直接拖进来，初始段数都按位置给，和按顺序加的一样。"""
    from PyQt5 import QtCore, QtGui
    from ecsuite.ui.widgets import Msg
    _, a, b = parts
    eis = win.eis_page
    win.show_page("eis")
    eis.sw_multi.setChecked(True)
    eis.parts.add_paths([str(b), str(a)])                               # 顺序反着加
    eis.parts.selectRow(1)
    eis.parts.move_current(-1)
    assert _groups(eis) == "ii" + "d" * 6 + "c" * 5
    assert [eis.parts.cellWidget(r, 3).value() for r in (0, 1)] == [2, 0]

    # 手动改过的跟着文件走；第一份没有初始段、后面却有：处理前问一句
    eis.parts.cellWidget(0, 3).setValue(1)
    eis.parts.selectRow(0)
    eis.parts.move_current(1)
    assert [s.initial_count for s in eis.parts.sources()] == [2, 1]
    eis.parts.cellWidget(0, 3).setValue(0)
    Msg.ask_answer = False
    n = len(Msg.history)
    eis.run_split()
    assert len(Msg.history) == n + 1 and "按测量先后排列" in Msg.history[-1][2] and not eis._busy()
    Msg.ask_answer = True

    # 拖放：第一份用页面上的初始段数
    eis.parts.clear_parts()
    eis.sw_multi.setChecked(False)
    eis.sp_init.setValue(3)
    eis.sw_multi.setChecked(True)
    mime = QtCore.QMimeData()
    mime.setUrls([QtCore.QUrl.fromLocalFile(str(p)) for p in (a, b)])
    eis.parts.dropEvent(QtGui.QDropEvent(QtCore.QPointF(5, 5), QtCore.Qt.CopyAction, mime, QtCore.Qt.LeftButton,
                                         QtCore.Qt.NoModifier))
    assert [s.initial_count for s in eis.parts.sources()] == [3, 0]


def test_reopen_switch_with_new_input_restarts_list(win, qapp, tmp_path, parts):  # noqa: F811
    """B1：关掉开关、换了输入文件再打开，清单从新文件开始；输入没变时清单保留。"""
    _, a, b = parts
    c = make_dh(tmp_path / "cellB_1.xlsx", INIT + DIS)
    eis = win.eis_page
    names = lambda: [Path(x["path"]).name for x in eis.parts.parts]   # noqa: E731
    eis.ed_in.setText(str(a))
    eis.sw_multi.setChecked(True)
    eis.parts.add_paths([str(b)])
    eis.sw_multi.setChecked(False)
    eis.sw_multi.setChecked(True)
    assert names() == ["run1.xlsx", "run2.xlsx"]
    eis.sw_multi.setChecked(False)
    eis.ed_in.setText(str(c))
    eis.sw_multi.setChecked(True)
    assert names() == ["cellB_1.xlsx"]


def test_single_part_with_forced_direction(win, qapp, tmp_path):  # noqa: F811
    """C2：只有一份、最后一条谱电位回弹：选“只有放电”后能照常处理。"""
    a = make_dh(tmp_path / "only.xlsx", INIT + DIS + [0.06])
    eis = win.eis_page
    eis.ed_in.setText(str(a))
    eis.sw_multi.setChecked(True)
    cb = eis.parts.cellWidget(0, 2)
    cb.setCurrentIndex(cb.findData("discharge"))
    eis.run_split()
    wait(qapp, idle(eis))
    assert "initial 2 / charge 0 / discharge 7" in eis.banner.label.text()
    assert (tmp_path / "only_eis_txt.zip").exists()


def test_result_name_of_merged_parts():
    """C1：换掉其中一份后名字不同，不会互相覆盖。"""
    name = lambda *ps: pipeline.result_base(ps[0], pipeline.SplitOptions(sources=[SplitSource(p) for p in ps]))  # noqa: E731
    assert name("a.xlsx") == "a" and name("a.xlsx", "b.xlsx") == "a+b_合并2份"
    assert name("a.xlsx", "b.xlsx") != name("a.xlsx", "c.xlsx")
    assert len(name(*[f"{k}" * 50 + ".xlsx" for k in range(4)])) < 70
