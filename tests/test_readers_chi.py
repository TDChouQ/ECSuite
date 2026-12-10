# -*- coding: utf-8 -*-
"""A1（readers / 东华 txt+csv）与 A2（chi_io / CHI 文件夹联动）测试。"""
import os
import zipfile
from datetime import datetime
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from conftest import eis_voltages, make_cv_excel, make_eis_excel, zarc
from ecsuite.core import chi_io, cv, eis_split, pipeline, readers


# ------------------------------------------------------------------ 合成数据助手
def _write_donghua_eis_text(path: Path, sep: str = ",", neg_zim: bool = False, n_freq: int = 21):
    f = np.logspace(5, -1, n_freq)
    lines = []
    for k, v in enumerate(eis_voltages(), 1):
        z = zarc(f, 2.5, 20 + 3 * k, 2e-4, 40 + 5 * k, 0.3)
        lines.append(f"Segment{k}(控制电位EIS)")
        z_hdr = "-Zim(Ω)" if neg_zim else "Zim(Ω)"
        lines.append(sep.join(["Freq(Hz)", "Zre(Ω)", z_hdr, "E(V)", "Time(s)"]))
        for i in range(n_freq):
            zim = -z.imag[i] if neg_zim else z.imag[i]
            lines.append(sep.join([
                repr(float(f[i])),
                repr(float(z.real[i])),
                repr(float(zim)),
                repr(float(v + 1e-4 * np.sin(i))),
                repr(float(0.5 * i)),
            ]))
    path.write_bytes(("\r\n".join(lines) + "\r\n").encode("utf-8"))
    return path


def _write_donghua_cv_text(path: Path, sep: str = ",", seg_label: str = "循环伏安法(Multiple CV)",
                           include_short_lead: bool = False):
    lines = []
    seg_no = 1
    if include_short_lead:
        lines.append(f"Segment{seg_no}({seg_label})")
        lines.append(sep.join(["E(V)", "I(A)"]))
        for j in range(15):
            lines.append(sep.join([f"{2.05 - 0.003 * j:.6g}", f"{-1e-7 * (j + 1):.6g}"]))
        seg_no += 1

    for k in range(1, 4):
        lines.append(f"Segment{seg_no}({seg_label})")
        lines.append(sep.join(["E(V)", "I(A)"]))
        e = np.concatenate([np.linspace(2.5, 4.3, 40), np.linspace(4.3, 2.5, 40)])
        cur = 1e-3 * np.sqrt(0.1 * k) * np.sin(np.linspace(0, 2 * np.pi, len(e)))
        for a, b in zip(e, cur):
            lines.append(sep.join([repr(float(a)), repr(float(b))]))
        lines.append("")
        seg_no += 1
    path.write_bytes(("\r\n".join(lines) + "\r\n").encode("utf-8"))
    return path


def _write_chi_eis(
    path: Path,
    date_str: str = "Oct. 28, 2024   19:30:57",
    init_e: float | None = 2.903,
    n_freq: int = 15,
    model: str = "CHI604E",
    r_ct: float = 40.0,
):
    f = np.logspace(5, -1, n_freq)
    z = zarc(f, 2.0, r_ct, 1e-3, 30.0, 0.2)
    mag = np.abs(z)
    phase = np.degrees(np.angle(z))
    lines = [
        date_str,
        "A.C. Impedance",
        r"File: c:\data\test.bin",
        f"Instrument Model:  {model}",
        "Header: ",
        "Note: ",
        "",
    ]
    if init_e is not None:
        lines.append(f"Init E (V) = {init_e}")
    lines += [
        "High Frequency (Hz) = 1e+5",
        "Low Frequency (Hz) = 0.1",
        "Imp SF",
        "Amplitude (V) = 0.005",
        "Quiet Time (sec) = 2",
        "Cycles (.1-1Hz) = 1",
        "",
        'Freq/Hz, Z\'/ohm, Z"/ohm, Z/ohm, Phase/deg',
        "",
    ]
    for i in range(n_freq):
        lines.append(f"{f[i]:.6e}, {z.real[i]:.6e}, {z.imag[i]:.6e}, {mag[i]:.6e}, {phase[i]:.2f}")
    path.write_bytes(("\r\n".join(lines) + "\r\n").encode("utf-8"))
    return path


def _write_chi_cv(
    path: Path,
    E: np.ndarray,
    I: np.ndarray,
    segments: int = 6,
    scan_rate: float = 1e-4,
    date_str: str = "May 13, 2025   18:04:26",
):
    lines = [
        date_str,
        "Cyclic Voltammetry",
        r"File: c:\data\cv.bin",
        "Instrument Model:  CHI604E",
        "Header: ",
        "Note: ",
        "",
        f"Init E (V) = {E[0]:g}",
        f"High E (V) = {float(np.max(E)):g}",
        f"Low E (V) = {float(np.min(E)):g}",
        "Init P/N = N",
        f"Scan Rate (V/s) = {scan_rate:g}",
        f"Segment = {segments}",
        "Sample Interval (V) = 0.001",
        "Quiet Time (sec) = 2",
        "Sensitivity (A/V) = 1e-6",
        "",
        "Results:",
        "",
        "Channel 1:",
        "Segment 1:",
        "Segment 2:",
        "",
        "Potential/V, Current/A",
        "",
    ]
    for e, cur in zip(E, I):
        lines.append(f"{e:.4f}, {cur:.6e}")
    path.write_bytes(("\r\n".join(lines) + "\r\n").encode("utf-8"))
    return path


# ------------------------------------------------------------------ A1: readers
def test_readers_txt_csv_xlsx_equivalence_eis(tmp_path):
    xlsx = make_eis_excel(tmp_path / "eis.xlsx", n_freq=21, with_noise_rows=False)
    txt = _write_donghua_eis_text(tmp_path / "eis.txt", sep=",", n_freq=21)
    csv = _write_donghua_eis_text(tmp_path / "eis.csv", sep=",", n_freq=21)

    s_xlsx = eis_split.collect_segments(xlsx, 2, lambda *_: None)
    s_txt = eis_split.collect_segments(txt, 2, lambda *_: None)
    s_csv = eis_split.collect_segments(csv, 2, lambda *_: None)

    assert len(s_xlsx) == len(s_txt) == len(s_csv) == 14
    for a, b, c in zip(s_xlsx, s_txt, s_csv):
        assert a.group == b.group == c.group
        assert a.fname == b.fname == c.fname
        assert a.voltage == pytest.approx(b.voltage, abs=1e-9)
        assert np.allclose(a.data.to_numpy(float), b.data.to_numpy(float), rtol=1e-9, atol=1e-12)
        assert np.allclose(b.data.to_numpy(float), c.data.to_numpy(float), rtol=1e-9, atol=1e-12)


def test_readers_txt_csv_xlsx_equivalence_cv_and_short_segment(tmp_path):
    txt = _write_donghua_cv_text(tmp_path / "cv.txt", sep=",", seg_label="循环伏安法", include_short_lead=True)
    csv = _write_donghua_cv_text(tmp_path / "cv.csv", sep=";", seg_label="自定义CV", include_short_lead=True)

    # 同时写出同内容的 xlsx
    sheets = readers.read_sheets(txt)
    xlsx = tmp_path / "cv.xlsx"
    sheets["Sheet1"].to_excel(xlsx, header=False, index=False)

    d_txt = tmp_path / "out_txt"
    d_csv = tmp_path / "out_csv"
    d_xls = tmp_path / "out_xls"
    cv.parse_one_excel(txt, d_txt, make_figures=False)
    cv.parse_one_excel(csv, d_csv, make_figures=False)
    cv.parse_one_excel(xlsx, d_xls, make_figures=False)

    # 4 个 Segment（含第 1 段 15 点短前导段，不能被丢弃或合并）
    for out_d in (d_txt, d_csv, d_xls):
        files = sorted(p.name for p in (out_d / "datas").glob("Segment*.txt"))
        assert files == ["Segment1.txt", "Segment2.txt", "Segment3.txt", "Segment4.txt"]
        seg1 = pd.read_csv(out_d / "datas" / "Segment1.txt", sep="\t")
        assert len(seg1) == 15

    for idx in range(1, 5):
        a = pd.read_csv(d_txt / "datas" / f"Segment{idx}.txt", sep="\t").to_numpy(float)
        b = pd.read_csv(d_csv / "datas" / f"Segment{idx}.txt", sep="\t").to_numpy(float)
        c = pd.read_csv(d_xls / "datas" / f"Segment{idx}.txt", sep="\t").to_numpy(float)
        assert np.allclose(a, b, rtol=1e-9, atol=1e-12)
        assert np.allclose(a, c, rtol=1e-9, atol=1e-12)


def test_readers_encoding_and_ragged_rows(tmp_path):
    # GBK 编码 + 变长行 + 空行 + 制表符回退
    p = tmp_path / "gbk_tab.txt"
    content = "Segment1(控制电位EIS)\r\n\r\nFreq(Hz)\tZre\tZim\tE(V)\r\n100\t1.5\t-0.5\t3.2\r\n"
    p.write_bytes(content.encode("gbk"))
    sheets = readers.read_sheets(p)
    assert list(sheets) == ["Sheet1"]
    df = sheets["Sheet1"]
    assert df.shape == (4, 4)
    assert df.iloc[0, 0] == "Segment1(控制电位EIS)" and pd.isna(df.iloc[0, 3])
    assert df.iloc[1].isna().all()


def test_detect_format(tmp_path):
    dh_xlsx = make_eis_excel(tmp_path / "dh.xlsx")
    dh_txt = _write_donghua_eis_text(tmp_path / "dh.txt")
    chi_eis = _write_chi_eis(tmp_path / "chi_eis.txt")
    chi_no_model = tmp_path / "chi_lsv.txt"
    chi_no_model.write_text("May 1, 2025   10:00:00\nLinear Sweep Voltammetry\nInit E (V) = 2\n", encoding="utf-8")
    unk_txt = tmp_path / "unk.txt"
    unk_txt.write_text("hello,world\n1,2\n", encoding="utf-8")
    unk_xlsx = tmp_path / "unk.xlsx"
    pd.DataFrame([["a", 1], ["b", 2]]).to_excel(unk_xlsx, header=False, index=False)

    assert readers.detect_format(dh_xlsx) == "donghua"
    assert readers.detect_format(dh_txt) == "donghua"
    assert readers.detect_format(chi_eis) == "chi"
    assert readers.detect_format(chi_no_model) == "chi"
    assert readers.detect_format(unk_txt) == "unknown"
    assert readers.detect_format(unk_xlsx) == "unknown"


# ------------------------------------------------------------------ A2: chi_io
def test_chi_header_and_eis_read(tmp_path):
    p = _write_chi_eis(tmp_path / "E01_OCP.txt", date_str="Oct. 28, 2024   19:30:57", init_e=2.903)
    hdr = chi_io.parse_chi_header(p)
    assert hdr["datetime"] == datetime(2024, 10, 28, 19, 30, 57)
    assert hdr["technique"] == "A.C. Impedance"
    assert hdr["model"] == "CHI604E"
    assert hdr["init_e"] == pytest.approx(2.903)
    assert hdr["high_freq"] == pytest.approx(1e5)
    assert hdr["low_freq"] == pytest.approx(0.1)
    assert hdr["amplitude"] == pytest.approx(0.005)
    assert hdr["quiet_time"] == pytest.approx(2.0)
    assert "Imp SF" in hdr["extra"]
    assert hdr["extra"]["Cycles (.1-1Hz)"] == "1"

    hdr2, df = chi_io.read_chi_eis(p)
    assert hdr2["model"] == "CHI604E"
    assert list(df.columns) == ["Freq", "Zre", "Zim"]
    assert len(df) == 15
    assert (df["Zim"] < 0).all()


def test_split_sweeps_triangle_noise_and_duplicate_vertex():
    # 3 个半圈：降 -> 升 -> 降，加入 1 点和 2 点噪声毛刺以及重复顶点
    s1 = np.linspace(2.0, 0.5, 20)
    s1[7] = s1[6] + 0.005                       # 1 点反转毛刺
    s2 = np.linspace(0.5, 2.0, 20)              # 重复顶点 0.5（s1[-1] == s2[0]）
    s2[10] = s2[9] - 0.002
    s2[11] = s2[10] - 0.002                     # 2 点反转毛刺（< 3 应忽略）
    s3 = np.linspace(2.0, 0.5, 20)[1:]          # 非重复顶点
    E = np.concatenate([s1, s2, s3])

    sweeps = chi_io.split_sweeps(E)
    assert len(sweeps) == 3
    # 相邻两段共享反转顶点
    for i in range(len(sweeps) - 1):
        assert sweeps[i][1] - 1 == sweeps[i + 1][0]
    assert sweeps[0][0] == 0 and sweeps[-1][1] == len(E)
    assert E[sweeps[0][1] - 1] == pytest.approx(0.5)
    assert E[sweeps[1][0]] == pytest.approx(0.5)
    assert E[sweeps[1][1] - 1] == pytest.approx(2.0)
    assert E[sweeps[2][0]] == pytest.approx(2.0)


def test_chi_cv_to_segments_and_cv_pipeline(tmp_path):
    # 5 个半圈（2 个完整圈 + 1 个奇数尾段），但表头写 Segment=6 以触发警告
    a = np.linspace(2.0, 0.1, 30)
    b = np.linspace(0.1, 2.0, 30)[1:]
    c = np.linspace(2.0, 0.1, 30)[1:]
    d = np.linspace(0.1, 2.0, 30)[1:]
    e = np.linspace(2.0, 0.1, 30)[1:]
    E = np.concatenate([a, b, c, d, e])
    I = 1e-4 * np.sin(np.linspace(0, 5 * np.pi, len(E)))

    p = _write_chi_cv(tmp_path / "chi_cv.txt", E, I, segments=6, scan_rate=2e-4)
    logs = []
    hdr, segs = chi_io.chi_cv_to_segments(p, log_fn=logs.append)
    assert hdr["scan_rate"] == pytest.approx(2e-4)
    assert hdr["init_pn"] == "N"
    assert len(segs) == 3                       # (1+2), (3+4), (5)
    assert [n for n, _ in segs] == [1, 2, 3]
    assert any("警告" in msg for msg in logs)

    # 直接走现有 CV 导出流程（生成 datas/SegmentX.txt、segment_extrema.xlsx、figures）
    res = cv.export_cv_zip(p, tmp_path / "out", make_figures=True, log=lambda *_: None)
    assert res["segments"] == 3
    with zipfile.ZipFile(res["zip_path"]) as zf:
        names = set(zf.namelist())
    for k in (1, 2, 3):
        assert f"datas/Segment{k}.txt" in names
        assert f"figures/Segment{k}.png" in names
    assert cv.EXTREMA_NAME in names


def test_load_chi_eis_folder_tags_ordering_and_pipeline(tmp_path):
    folder = tmp_path / "LFP_insitu"
    folder.mkdir()

    # 带标准命名的文件（含编号 >= 10 测试按数字而非字典序排）
    _write_chi_eis(folder / "E01_OCP.txt", init_e=3.012, date_str="Oct. 28, 2024   10:00:00")
    _write_chi_eis(folder / "E02_OCP.txt", init_e=None, date_str="Oct. 28, 2024   10:05:00")  # 无 init_e → 跳过
    _write_chi_eis(folder / "E04_FC4500.txt", init_e=4.499, date_str="Oct. 28, 2024   10:10:00")
    _write_chi_eis(folder / "E06_FD2500.txt", init_e=2.501, date_str="Oct. 28, 2024   10:15:00")
    _write_chi_eis(folder / "E08_C3500.txt", init_e=3.501, date_str="Oct. 28, 2024   10:20:00")
    _write_chi_eis(folder / "E10_C4000.txt", init_e=4.001, date_str="Oct. 28, 2024   10:25:00")
    _write_chi_eis(folder / "E12_D3500.txt", init_e=3.498, date_str="Oct. 28, 2024   10:30:00")
    _write_chi_eis(folder / "E14_D3500.txt", init_e=3.499, date_str="Oct. 28, 2024   10:35:00")  # 同组同电位重名
    # 混入非 EIS 文件（应跳过并记录日志）
    (folder / "P03_FC4500.txt").write_text(
        "Oct. 28, 2024   10:08:00\nChronopotentiometry\nInstrument Model: CHI604E\n", encoding="utf-8"
    )

    logs = []
    segs = chi_io.load_chi_eis_folder(folder, log_fn=logs.append)
    assert len(segs) == 7
    assert [s.sheet for s in segs] == [
        "E01_OCP.txt", "E04_FC4500.txt", "E06_FD2500.txt",
        "E08_C3500.txt", "E10_C4000.txt", "E12_D3500.txt", "E14_D3500.txt",
    ]
    assert [s.group for s in segs] == [
        "initial", "initial", "initial", "charge", "charge", "discharge", "discharge"
    ]
    assert [s.voltage for s in segs] == pytest.approx([3.012, 4.5, 2.5, 3.5, 4.0, 3.5, 3.5])
    assert segs[-2].fname == "3.5000" and segs[-1].fname == "3.5000_1"
    for s in segs:
        assert list(s.data.columns) == ["Freq", "Zre", "Zim", "E"]
        assert (s.data["E"] == s.voltage).all()
    assert any("P03_FC4500.txt" in m for m in logs)
    assert any("E02_OCP.txt" in m for m in logs)

    # 端到端 chi_folder_to_drt_input
    out = tmp_path / "out"
    res = pipeline.chi_folder_to_drt_input(folder, out, pipeline.SplitOptions(only_three=True), log=lambda *_: None)
    assert Path(res["zip_path"]).name == "LFP_insitu_eis_txt.zip"
    assert Path(res["drt_dir"]).name == "LFP_insitu_DRT输入"
    assert res["count"] == 7
    assert res["by_group"] == {"initial": 3, "charge": 2, "discharge": 2}
    man = eis_split.read_manifest(res["drt_dir"])
    assert man is not None and len(man["items"]) == 7
    for it in man["items"]:
        assert (Path(res["drt_dir"]) / it["file"]).is_file()


def test_load_chi_eis_folder_fallback_ordering_and_monotonic_groups(tmp_path):
    # 无 E{nn}_ 前缀、无标签：按时间排序并用 classify_segments_monotonic 分组
    f1 = tmp_path / "by_time"
    f1.mkdir()
    specs = [
        ("z_first.txt", "Oct. 28, 2024   10:00:00", 3.0),
        ("a_second.txt", "Oct. 28, 2024   10:10:00", 3.0),
        ("m_third.txt", "Oct. 28, 2024   10:20:00", 3.5),
        ("b_fourth.txt", "Oct. 28, 2024   10:30:00", 4.0),
        ("c_fifth.txt", "Oct. 28, 2024   10:40:00", 3.5),
    ]
    for name, dt, v in specs:
        _write_chi_eis(f1 / name, date_str=dt, init_e=v)
    segs = chi_io.load_chi_eis_folder(f1, initial_count=2, log_fn=lambda *_: None)
    assert [s.sheet for s in segs] == [x[0] for x in specs]
    assert [s.group for s in segs] == ["initial", "initial", "charge", "charge", "discharge"]

    # 无日期：按文件名自然排序（eis_2 在 eis_10 之前）
    f2 = tmp_path / "by_natural"
    f2.mkdir()
    for idx, v in [(1, 3.0), (2, 3.5), (10, 4.0)]:
        _write_chi_eis(f2 / f"eis_{idx}.txt", date_str="invalid date", init_e=v)
    segs2 = chi_io.load_chi_eis_folder(f2, initial_count=1, log_fn=lambda *_: None)
    assert [s.sheet for s in segs2] == ["eis_1.txt", "eis_2.txt", "eis_10.txt"]


# ------------------------------------------------------------------ Task C 回归测试（G1 / G5 / G7）
def test_g1_cv_rejects_eis_file_and_skips_bad_block(tmp_path):
    # 把原位 EIS 文件送进 CV 解析器 → 必须报明确的中文错误，不得静默导出
    eis_txt = _write_donghua_eis_text(tmp_path / "eis_as_cv.txt")
    with pytest.raises(ValueError, match="未找到 E/I 两列"):
        cv.read_donghua_cv_segments(eis_txt, log_fn=lambda *_: None)
    with pytest.raises(ValueError, match="未找到 E/I 两列"):
        cv.parse_one_excel(eis_txt, tmp_path / "out_bad", make_figures=False, log_fn=lambda *_: None)

    # 单个文件里混入 1 个无 E/I 表头的坏块 + 2 个正常 CV 块 → 跳过坏块并写日志
    mixed = tmp_path / "mixed.txt"
    mixed.write_bytes((
        "Segment1(控制电位EIS)\r\n"
        "Freq(Hz),Zre(Ω),Zim(Ω),E(V)\r\n"
        "1000,10,-5,3.5\r\n"
        "Segment2(循环伏安法(Multiple CV))\r\n"
        "E(V),I(A)\r\n"
        "2.5,0.001\r\n3.0,0.002\r\n"
        "Segment3(循环伏安法(Multiple CV))\r\n"
        "E(V),I(A)\r\n"
        "2.5,-0.001\r\n3.0,-0.002\r\n"
    ).encode("utf-8"))
    logs = []
    segs = cv.read_donghua_cv_segments(mixed, log_fn=logs.append)
    assert [n for n, _ in segs] == [2, 3]
    assert any("跳过 Segment1" in m for m in logs)


def test_g5_negative_potential_tag_roundtrip(tmp_path):
    from ecsuite.core.methods import CellType, InsituParams, build_insitu_steps

    p = InsituParams(
        cell_type=CellType.CATHODE,
        upper=0.5,
        lower=-0.5,
        current=1e-4,
        charge_points=[-0.1, 0.5],
        discharge_points=[0.2, -0.5],
        formation_eis="cutoff",
        n_ocp_eis=1,
    )
    steps = build_insitu_steps(p)
    folder = tmp_path / "neg_eis"
    folder.mkdir()
    for st in steps:
        if st.kind == "eis":
            init_e = 0.05 if st.target is None else st.target
            _write_chi_eis(folder / f"{st.filename}.txt", init_e=init_e)
        elif st.kind == "cp":
            # 同时放入拆分的 _2 后缀恒流文件，验证导入器正常跳过
            for suf in ("", "_2"):
                (folder / f"{st.filename}{suf}.txt").write_text(
                    "Oct. 28, 2024   10:00:00\nChronopotentiometry\nInstrument Model: CHI604E\n",
                    encoding="utf-8",
                )

    segs = chi_io.load_chi_eis_folder(folder, log_fn=lambda *_: None)
    assert [(s.sheet, s.voltage, s.group) for s in segs] == [
        ("E01_OCP.txt", pytest.approx(0.05), "initial"),
        ("E03_FC500.txt", pytest.approx(0.5), "initial"),
        ("E05_FDN500.txt", pytest.approx(-0.5), "initial"),
        ("E07_CN100.txt", pytest.approx(-0.1), "charge"),
        ("E09_C500.txt", pytest.approx(0.5), "charge"),
        ("E11_D200.txt", pytest.approx(0.2), "discharge"),
        ("E13_DN500.txt", pytest.approx(-0.5), "discharge"),
    ]


def test_g7_chi_folder_keyword_fallback_grouping(tmp_path):
    folder = tmp_path / "legacy_names"
    folder.mkdir()
    # 文件名无 E{nn}_TAG，故意按字母序与时间序不同，检查按表头时间排序 + 关键词分组（discharge 优先于 charge）
    files = [
        ("ocp-eis-1.txt", "Oct. 28, 2024   10:00:00", 2.95),
        ("discharge-eis1.txt", "Oct. 28, 2024   10:10:00", 1.50),
        ("dis_02.txt", "Oct. 28, 2024   10:20:00", 0.50),
        ("charge-eis1.txt", "Oct. 28, 2024   10:30:00", 1.20),
        ("chg_02.txt", "Oct. 28, 2024   10:40:00", 2.80),
    ]
    for name, dt, v in files:
        _write_chi_eis(folder / name, date_str=dt, init_e=v)

    logs = []
    segs = chi_io.load_chi_eis_folder(folder, initial_count=2, log_fn=logs.append)
    assert [(s.sheet, s.group) for s in segs] == [
        ("ocp-eis-1.txt", "initial"),
        ("discharge-eis1.txt", "discharge"),
        ("dis_02.txt", "discharge"),
        ("charge-eis1.txt", "charge"),
        ("chg_02.txt", "charge"),
    ]
    assert any("文件名关键词" in m for m in logs)


# ------------------------------------------------------------------ 真实样本测试（需 ECSUITE_SAMPLES）
def _samples_dir() -> Path:
    env = os.environ.get("ECSUITE_SAMPLES")
    if not env:
        pytest.skip("未设置环境变量 ECSUITE_SAMPLES，跳过真实样本测试。")
    p = Path(env)
    if not p.is_dir():
        pytest.skip(f"ECSUITE_SAMPLES 路径不存在：{p}")
    return p


def test_real_samples_donghua_eis_txt_vs_xlsx():
    sdir = _samples_dir()
    txt = sdir / "dh_EtOH_insitu_EIS.txt"
    xlsx = sdir / "dh_EtOH_insitu_EIS.xlsx"
    assert readers.detect_format(txt) == "donghua"
    assert readers.detect_format(xlsx) == "donghua"

    s_txt = eis_split.collect_segments(txt, log_fn=lambda *_: None)
    s_xls = eis_split.collect_segments(xlsx, log_fn=lambda *_: None)
    assert len(s_txt) == len(s_xls) == 34
    for a, b in zip(s_txt, s_xls):
        assert a.group == b.group and a.fname == b.fname
        assert np.allclose(a.data.to_numpy(float), b.data.to_numpy(float), rtol=1e-9, atol=1e-12)


def test_real_samples_donghua_cv_txt_vs_xlsx():
    sdir = _samples_dir()
    txt = sdir / "dh_EtOH_CV.txt"
    xlsx = sdir / "dh_EtOH_CV.xlsx"
    assert readers.detect_format(txt) == "donghua"
    assert readers.detect_format(xlsx) == "donghua"

    c_txt = cv.read_donghua_cv_segments(txt)
    c_xls = cv.read_donghua_cv_segments(xlsx)
    assert len(c_txt) == len(c_xls) == 14
    assert len(c_txt[0][1]) == 53               # Segment1 53 点前导段必须保留
    for (n1, d1), (n2, d2) in zip(c_txt, c_xls):
        assert n1 == n2 and d1.shape == d2.shape
        # 东华软件导出 .txt 为 6 位有效数字，.xlsx 为 7 位有效数字（最大相对差 ~1e-7）
        assert np.allclose(d1.to_numpy(float), d2.to_numpy(float), rtol=1e-6, atol=1e-12)


def test_real_samples_chi_eis_and_cv(tmp_path):
    sdir = _samples_dir()
    eis_p = sdir / "chi_eis_sample_0.txt"
    cv_p = sdir / "chi_cv_sample_01.txt"
    assert readers.detect_format(eis_p) == "chi"
    assert readers.detect_format(cv_p) == "chi"

    h_eis, df_eis = chi_io.read_chi_eis(eis_p)
    assert h_eis["datetime"] == datetime(2024, 10, 28, 19, 30, 57)
    assert h_eis["technique"] == "A.C. Impedance"
    assert h_eis["model"] == "CHI604E"
    assert h_eis["init_e"] == pytest.approx(2.903)
    assert list(df_eis.columns) == ["Freq", "Zre", "Zim"]
    assert (df_eis["Zim"] < 0).all()

    h_cv, df_cv = chi_io.read_chi_cv(cv_p)
    assert len(df_cv) == 11940
    assert h_cv["scan_rate"] == pytest.approx(1e-4)
    assert h_cv["segments"] == pytest.approx(6.0)
    sweeps = chi_io.split_sweeps(df_cv["E"].to_numpy())
    assert len(sweeps) == 6
    assert [s[0] for s in sweeps[1:]] == [1990, 3980, 5970, 7960, 9950]

    logs = []
    _, segs = chi_io.chi_cv_to_segments(cv_p, log_fn=logs.append)
    assert len(segs) == 3 and not logs
    res = cv.export_cv_zip(cv_p, tmp_path, make_figures=False, log=lambda *_: None)
    assert res["segments"] == 3
