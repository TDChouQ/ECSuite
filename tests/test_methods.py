# -*- coding: utf-8 -*-
"""A3（方法生成器 protocol / chi_macro / donghua_xml）与 Acceptance 1–3 测试。"""
import os
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

from ecsuite.core.methods import (
    CVParams,
    CellType,
    InsituParams,
    build_cv_steps,
    build_insitu_steps,
    chi_macro,
    donghua_xml,
    fmt_num,
    format_rate_mv,
    insitu_warnings,
    make_points,
    validate_cv,
    validate_insitu,
)


# ------------------------------------------------------------------ 通用工具 & 辅助
# 参考资料目录：默认是仓库上一级的 ref\（ref\chi\macros、ref\donghua），可用 ECSUITE_REF 指定。
REF_ROOT = Path(os.environ.get("ECSUITE_REF", Path(__file__).resolve().parents[2] / "ref"))


def _ref_dir(*parts: str) -> Path:
    p = REF_ROOT.joinpath(*parts)
    if not p.is_dir():
        pytest.skip(f"未找到参考目录：{p}")
    return p


def _parse_chi_blocks(text: str) -> list[list[str]]:
    blocks, cur = [], []
    for raw in text.splitlines():
        ln = raw.strip()
        if not ln:
            if cur:
                blocks.append(cur)
                cur = []
            continue
        cur.append(ln)
    if cur:
        blocks.append(cur)
    return blocks


def _norm_chi_cmd(line: str):
    if "=" in line:
        k, v = line.split("=", 1)
        if k in ("save", "tsave"):
            return (k, "<FILE>")
        try:
            return (k, float(v))
        except ValueError:
            return (k, v)
    return (line, None)


def _dump_donghua_steps(xml_bytes: bytes) -> list[tuple[int, str, dict[tuple[str, str], str]]]:
    """解析东华方法 XML，返回 [(层级, ExperimentName, {(ParamId, ParamName): 非空 ParamValue}), ...]。"""
    root = ET.fromstring(xml_bytes)
    out = []

    def walk(el: ET.Element, depth: int = 0):
        bv = el.find("BaseView")
        if bv is not None:
            ename = bv.attrib.get("ExperimentName", "")
            params = {}
            for u in bv.findall("./UIParamList/UIParam"):
                val = u.attrib.get("ParamValue", "")
                if val != "":
                    params[(u.attrib["ParamId"], u.attrib["ParamName"].strip())] = val
            out.append((depth, ename, params))
        for ch in el.findall("ExperimentInfo"):
            walk(ch, depth + 1)

    for ch in root.findall("ExperimentInfo"):
        walk(ch, 0)
    return out


def _norm_xml_val(v: str):
    try:
        return float(v)
    except ValueError:
        return v


# ------------------------------------------------------------------ 基础函数
def test_fmt_num_and_make_points():
    assert fmt_num(0.0) == "0"
    assert fmt_num(100000.0) == "100000"
    assert fmt_num(4.5) == "4.5"
    assert fmt_num(4.5e-5) == "0.000045"
    assert fmt_num(1e-6) == "0.000001"
    # G4: 永不使用科学计数法，定点最多 10 位小数
    assert fmt_num(5e-7) == "0.0000005"
    assert fmt_num(1e-7) == "0.0000001"
    assert format_rate_mv(1e-4) == "0p1"
    assert format_rate_mv(1e-3) == "1"

    assert make_points(3.0, 4.0, 0.2) == [3.0, 3.2, 3.4, 3.6, 3.8, 4.0]
    assert make_points(2.0, 1.0, 0.25) == [2.0, 1.75, 1.5, 1.25, 1.0]
    assert make_points(2.0, 0.5, 0.4) == [2.0, 1.6, 1.2, 0.8, 0.5]
    with pytest.raises(ValueError):
        make_points(1.0, 2.0, 0.0)


# ------------------------------------------------------------------ T2: 逐个 CP 块手写期望值对照
@pytest.mark.parametrize("cell_type,upper,lower,c_pts,d_pts,expected_chi_cps,expected_dh_cps", [
    (
        CellType.CATHODE, 4.3, 2.5, [3.0, 3.8, 4.3], [3.8, 3.0, 2.5],
        # (pn, eh, el) 顺序：化成充→4.3、化成放→2.5、充电 3.0/3.8/4.3、放电 3.8/3.0/2.5
        [("p", 4.3, 2.5), ("n", 4.3, 2.5),
         ("p", 3.0, 2.5), ("p", 3.8, 2.5), ("p", 4.3, 2.5),
         ("n", 4.3, 3.8), ("n", 4.3, 3.0), ("n", 4.3, 2.5)],
        # (signed_mA, comparator, cutoff_V)
        [(0.1, "≥", 4.3), (-0.1, "≤", 2.5),
         (0.1, "≥", 3.0), (0.1, "≥", 3.8), (0.1, "≥", 4.3),
         (-0.1, "≤", 3.8), (-0.1, "≤", 3.0), (-0.1, "≤", 2.5)],
    ),
    (
        CellType.ANODE, 3.0, 0.01, [0.5, 1.5, 3.0], [2.0, 1.0, 0.01],
        # (pn, eh, el) 顺序：化成放→0.01、化成充→3.0、放电 2.0/1.0/0.01、充电 0.5/1.5/3.0
        [("n", 3.0, 0.01), ("p", 3.0, 0.01),
         ("n", 3.0, 2.0), ("n", 3.0, 1.0), ("n", 3.0, 0.01),
         ("p", 0.5, 0.01), ("p", 1.5, 0.01), ("p", 3.0, 0.01)],
        [(-0.1, "≤", 0.01), (0.1, "≥", 3.0),
         (-0.1, "≤", 2.0), (-0.1, "≤", 1.0), (-0.1, "≤", 0.01),
         (0.1, "≥", 0.5), (0.1, "≥", 1.5), (0.1, "≥", 3.0)],
    ),
    (
        CellType.FULL, 4.3, 2.5, [3.0, 3.8, 4.3], [3.8, 3.0, 2.5],
        [("p", 4.3, 2.5), ("n", 4.3, 2.5),
         ("p", 3.0, 2.5), ("p", 3.8, 2.5), ("p", 4.3, 2.5),
         ("n", 4.3, 3.8), ("n", 4.3, 3.0), ("n", 4.3, 2.5)],
        [(0.1, "≥", 4.3), (-0.1, "≤", 2.5),
         (0.1, "≥", 3.0), (0.1, "≥", 3.8), (0.1, "≥", 4.3),
         (-0.1, "≤", 3.8), (-0.1, "≤", 3.0), (-0.1, "≤", 2.5)],
    ),
])
def test_insitu_all_cell_types_chi_and_donghua(
    cell_type, upper, lower, c_pts, d_pts, expected_chi_cps, expected_dh_cps
):
    p = InsituParams(
        cell_type=cell_type,
        upper=upper,
        lower=lower,
        current=1e-4,
        charge_points=c_pts,
        discharge_points=d_pts,
        do_formation=True,
        formation_eis="cutoff",
        n_ocp_eis=1,
        folder=r"C:\chi\test",
    )
    assert validate_insitu(p) == []
    steps = build_insitu_steps(p)
    assert len(steps) == 17
    assert [s.n for s in steps] == list(range(1, 18))

    # CHI 输出：逐个恒流块断言 (pn, eh, el) 与手写期望完全一致，且以 end\r\n 结尾（A1）
    mcr = chi_macro.render_insitu(steps, p)
    mcr.encode("ascii")
    assert "\r\n" in mcr and mcr.endswith("\r\nend\r\n")
    assert mcr.startswith(r"folder: C:\chi\test" + "\r\nfileoverride\r\n")
    blocks = _parse_chi_blocks(mcr)
    cp_blocks = [b for b in blocks if b[0] == "tech=cp"]
    actual_chi_cps = []
    for b in cp_blocks:
        kv = dict(ln.split("=", 1) for ln in b if "=" in ln)
        actual_chi_cps.append((kv["pn"], float(kv["eh"]), float(kv["el"])))
    assert actual_chi_cps == expected_chi_cps

    # 东华 XML 输出：逐个恒电流节点断言 (signed_mA, comparator, cutoff_V) 与手写期望完全一致
    xml_bytes = donghua_xml.render_insitu_xml(steps, p)
    assert b"\r\n" in xml_bytes and xml_bytes.startswith(b'<?xml version="1.0"?>\r\n')
    root = ET.fromstring(xml_bytes)
    assert all(bv.attrib.get("OpenCircuitValue") == "0" for bv in root.iter("BaseView"))
    dump = _dump_donghua_steps(xml_bytes)
    assert len(dump) == 21
    cp_nodes = [params for _, ename, params in dump if ename == "恒电流"]
    actual_dh_cps = []
    for cp_p in cp_nodes:
        assert cp_p[("165", "优先级")] == "电压"
        actual_dh_cps.append((
            float(cp_p[("25", "阶跃电位(V)")]),
            cp_p[("76", "电位(V)")],
            float(cp_p[("77", "电位(V)")]),
        ))
    assert actual_dh_cps == expected_dh_cps


@pytest.mark.parametrize("cell_type", [CellType.CATHODE, CellType.ANODE, CellType.FULL])
def test_cv_all_cell_types_chi_and_donghua(cell_type):
    upper, lower = (2.0, 0.01) if cell_type == CellType.ANODE else (4.3, 2.5)
    p = CVParams(cell_type=cell_type, upper=upper, lower=lower, folder=r"C:\chi\cv")
    assert validate_cv(p) == []
    steps = build_cv_steps(p)

    # 1 LSV + 6 CV
    assert len(steps) == 7
    assert steps[0].kind == "lsv" and steps[0].filename == "CV00_OCP"
    assert [s.filename for s in steps[1:]] == [
        "CV01_0p1", "CV02_0p2", "CV03_0p4", "CV04_0p6", "CV05_0p8", "CV06_1"
    ]

    expected_pn = "n" if cell_type == CellType.ANODE else "p"
    expected_start = upper if cell_type == CellType.ANODE else lower
    expected_end = lower if cell_type == CellType.ANODE else upper
    assert p.start == expected_start and p.end == expected_end

    # CHI 输出
    mcr = chi_macro.render_cv(steps, p)
    mcr.encode("ascii")
    assert f"pn={expected_pn}" in mcr
    assert f"ei={fmt_num(expected_start)}" in mcr
    assert f"ef={fmt_num(expected_end)}" in mcr
    assert "cl=6" in mcr and "cl=4" in mcr

    # 东华 XML 输出
    xml_bytes = donghua_xml.render_cv_xml(steps, p)
    dump = _dump_donghua_steps(xml_bytes)
    assert len(dump) == 7                       # 1 循环试验 + 6 Multiple CV
    cv_nodes = [params for _, ename, params in dump if ename == "循环伏安法(Multiple CV)"]
    assert len(cv_nodes) == 6
    # 第 1 步从 OCP 起扫，后续不使用最初电位
    assert cv_nodes[0][("48", "最初电位(V)")] == "0"
    assert cv_nodes[0][("52", "最初电位(V)")] == "vs OC"
    assert cv_nodes[0][("61", "最初电位(V)")] == "最初电位(V)"
    assert cv_nodes[1][("52", "最初电位(V)")] == "vs Ref"
    assert cv_nodes[1][("61", "最初电位(V)")] == "不使用"
    # 顶点 1 = 起始界限，顶点 2 = 另一界限；循环次数是圈数而非段数
    assert float(cv_nodes[0][("49", "顶点电位1")]) == pytest.approx(expected_start)
    assert float(cv_nodes[0][("50", "顶点电位2")]) == pytest.approx(expected_end)
    assert cv_nodes[0][("56", "循环次数")] == "3"
    assert cv_nodes[1][("56", "循环次数")] == "2"


# ------------------------------------------------------------------ 校验与 CHI 量程
def test_validation_errors_and_capacity_warning():
    bad = InsituParams(
        cell_type=CellType.CATHODE,
        upper=2.5,
        lower=4.5,                              # 上限 <= 下限
        current=-1e-4,                          # 负电流
        charge_points=[3.0, 2.8, 5.0],          # 非递增且超窗
        discharge_points=[3.0, 3.5],            # 非递减
        formation_eis="bad",
    )
    errs = validate_insitu(bad)
    assert len(errs) >= 5
    assert any("上限电位" in e for e in errs)
    assert any("电流" in e for e in errs)
    assert any("严格递增" in e for e in errs)
    assert any("严格递减" in e for e in errs)

    # 容量预估时间超限警告（不阻止生成）
    p_warn = InsituParams(
        cell_type=CellType.ANODE,
        upper=3.0,
        lower=0.01,
        current=1e-4,                           # 0.1 mA
        charge_points=[1.0, 3.0],
        discharge_points=[2.0, 0.01],
        cp_time_limit=10000,
        capacity_mah=5.0,                       # 5 * 3.6 / 1e-4 = 180000 s > 10000 s
    )
    warns = []
    assert validate_insitu(p_warn, warnings=warns) == []
    assert len(warns) == 1 and "180000" in warns[0]
    assert insitu_warnings(p_warn) == warns

    # CV 校验
    bad_cv = CVParams(CellType.ANODE, upper=2.0, lower=0.01, start=3.0, rates_cycles=[])
    cv_errs = validate_cv(bad_cv)
    assert any("起始电位" in e for e in cv_errs)
    assert any("不能为空" in e for e in cv_errs)


def test_chi_range_checks_raise_value_error():
    base = InsituParams(
        cell_type=CellType.CATHODE,
        upper=4.5,
        lower=2.5,
        current=4.5e-5,
        charge_points=[3.5, 4.5],
        discharge_points=[3.5, 2.5],
        folder=r"C:\chi\ok",
    )
    # 各项超量程
    for override in [
        dict(current=0.3),                      # > 0.25 A
        dict(cp_time_limit=200000),             # > 100000 s
        dict(cp_interval=60),                   # > 32 s
        dict(f_high=2e5),                       # > 100000 Hz
        dict(f_low=1e-5),                       # < 0.0001 Hz
        dict(amp=0.5),                          # > 0.4 V
        dict(qt=150000),                        # > 100000 s
        dict(folder=r"C:\中文路径\data"),        # 非 ASCII
    ]:
        p = InsituParams(**{**base.__dict__, **override})
        with pytest.raises(ValueError):
            chi_macro.render_insitu(build_insitu_steps(p), p)

    # CV 超量程
    bad_cv = CVParams(CellType.ANODE, upper=2.0, lower=0.01, sample_interval=0.1, folder=r"C:\chi\cv")
    with pytest.raises(ValueError, match="si"):
        chi_macro.render_cv(build_cv_steps(bad_cv), bad_cv)


# ------------------------------------------------------------------ Task C 审计回归测试（手写期望）
def test_s2_chi_cp_min_span_and_donghua_unaffected():
    # 正极 2.5–4.5，充电点含 2.5（eh==el）和 2.51（差 0.01 < 0.02），放电点含 4.5
    p_bad = InsituParams(
        cell_type=CellType.CATHODE,
        upper=4.5,
        lower=2.5,
        current=1e-4,
        charge_points=[2.5, 2.51, 3.5, 4.5],
        discharge_points=[4.5, 4.49, 3.5, 2.5],
        folder=r"C:\chi\lfp",
    )
    chi_errs = chi_macro.validate_chi_insitu(p_bad)
    assert any("2.5 V" in e and "0.02 V" in e for e in chi_errs)
    assert any("2.51 V" in e and "0.02 V" in e for e in chi_errs)
    assert any("4.5 V" in e and "0.02 V" in e for e in chi_errs)
    assert any("4.49 V" in e and "0.02 V" in e for e in chi_errs)
    with pytest.raises(ValueError, match="0.02 V"):
        chi_macro.render_insitu(build_insitu_steps(p_bad), p_bad)

    # 东华不受 0.02 V 限制（参考文件本身就有 0.01 V 充电步）
    assert validate_insitu(p_bad) == []
    dh_xml = donghua_xml.render_insitu_xml(build_insitu_steps(p_bad), p_bad)
    assert len(dh_xml) > 1000

    # 充电从 lower+0.1=2.6 到 4.5，放电从 upper-0.1=4.4 到 2.5 → CHI 校验通过
    p_ok = InsituParams(
        cell_type=CellType.CATHODE,
        upper=4.5,
        lower=2.5,
        current=1e-4,
        charge_points=make_points(2.6, 4.5, 0.1),
        discharge_points=make_points(4.4, 2.5, 0.1),
        folder=r"C:\chi\lfp",
    )
    assert chi_macro.validate_chi_insitu(p_ok) == []


def test_m1_chi_cp_auto_split_and_suffixes():
    # 容量 5 mAh，电流 0.0001 A → 估算 180000 s，上限 100000 s → 拆成 2 段
    p2 = InsituParams(
        cell_type=CellType.CATHODE,
        upper=4.5,
        lower=2.5,
        current=1e-4,
        charge_points=[3.5],
        discharge_points=[3.0],
        do_formation=True,
        formation_eis="ocp",
        n_ocp_eis=1,
        cp_time_limit=100000,
        capacity_mah=5.0,
        folder=r"C:\chi\split2",
    )
    mcr = chi_macro.render_insitu(build_insitu_steps(p2), p2)
    saves = [ln.split("=", 1)[1] for ln in mcr.splitlines() if ln.startswith("save=")]
    # 手写期望：1 OCP + 2*(2段化成CP) + 1 化成后OCP + 2段充电CP + 1 充电EIS + 2段放电CP + 1 放电EIS
    assert saves == [
        "E01_OCP",
        "P02_FC4500", "P02_FC4500_2",
        "P03_FD2500", "P03_FD2500_2",
        "E04_OCP",
        "P05_C3500", "P05_C3500_2",
        "E06_C3500",
        "P07_D3000", "P07_D3000_2",
        "E08_D3000",
    ]

    # 容量 7 mAh → 252000 s → ceil(2.52)=3 段（含 _2, _3 后缀）
    p3 = InsituParams(**{**p2.__dict__, "capacity_mah": 7.0, "do_formation": False, "discharge_points": []})
    mcr3 = chi_macro.render_insitu(build_insitu_steps(p3), p3)
    saves3 = [ln.split("=", 1)[1] for ln in mcr3.splitlines() if ln.startswith("save=")]
    assert saves3 == ["E01_OCP", "P02_C3500", "P02_C3500_2", "P02_C3500_3", "E03_C3500"]


def test_m2_donghua_cv_custom_start_vs_chi():
    # 正极 2.5–4.3，关闭 from_ocp，自定义起点 3.0：首扫必须向上（至 4.3）
    p_cat = CVParams(
        cell_type=CellType.CATHODE, upper=4.3, lower=2.5, start=3.0,
        rates_cycles=[(1e-4, 2)], from_ocp=False, folder=r"C:\chi\cv",
    )
    mcr_cat = chi_macro.render_cv(build_cv_steps(p_cat), p_cat)
    assert "ei=3\r\neh=4.3\r\nel=2.5\r\nef=4.3\r\npn=p\r\n" in mcr_cat
    dump_cat = _dump_donghua_steps(donghua_xml.render_cv_xml(build_cv_steps(p_cat), p_cat))
    cv_cat = dump_cat[1][2]
    assert cv_cat[("48", "最初电位(V)")] == "3"
    assert cv_cat[("52", "最初电位(V)")] == "vs Ref"
    assert cv_cat[("61", "最初电位(V)")] == "最初电位(V)"
    assert cv_cat[("49", "顶点电位1")] == "4.3"
    assert cv_cat[("50", "顶点电位2")] == "2.5"

    # 负极 0.01–2.0，关闭 from_ocp，自定义起点 1.5：首扫必须向下（至 0.01）
    p_an = CVParams(
        cell_type=CellType.ANODE, upper=2.0, lower=0.01, start=1.5,
        rates_cycles=[(1e-4, 2)], from_ocp=False, folder=r"C:\chi\cv",
    )
    mcr_an = chi_macro.render_cv(build_cv_steps(p_an), p_an)
    assert "ei=1.5\r\neh=2\r\nel=0.01\r\nef=0.01\r\npn=n\r\n" in mcr_an
    dump_an = _dump_donghua_steps(donghua_xml.render_cv_xml(build_cv_steps(p_an), p_an))
    cv_an = dump_an[1][2]
    assert cv_an[("48", "最初电位(V)")] == "1.5"
    assert cv_an[("52", "最初电位(V)")] == "vs Ref"
    assert cv_an[("61", "最初电位(V)")] == "最初电位(V)"
    assert cv_an[("49", "顶点电位1")] == "0.01"
    assert cv_an[("50", "顶点电位2")] == "2"

    # 负极默认起点（start=2.0, from_ocp=False）：保持顶点1=2、顶点2=0.01、最初电位不使用
    p_an_def = CVParams(
        cell_type=CellType.ANODE, upper=2.0, lower=0.01,
        rates_cycles=[(1e-4, 2)], from_ocp=False, folder=r"C:\chi\cv",
    )
    cv_def = _dump_donghua_steps(donghua_xml.render_cv_xml(build_cv_steps(p_an_def), p_an_def))[1][2]
    assert cv_def[("49", "顶点电位1")] == "2" and cv_def[("50", "顶点电位2")] == "0.01"
    assert cv_def[("61", "最初电位(V)")] == "不使用"

    # from_ocp=True 时东华忽略自定义 start，顶点1=2、顶点2=0.01
    p_an_ocp = CVParams(
        cell_type=CellType.ANODE, upper=2.0, lower=0.01, start=1.5,
        rates_cycles=[(1e-4, 2), (2e-4, 2)], from_ocp=True,
    )
    dump_ocp = _dump_donghua_steps(donghua_xml.render_cv_xml(build_cv_steps(p_an_ocp), p_an_ocp))
    assert dump_ocp[1][2][("48", "最初电位(V)")] == "0" and dump_ocp[1][2][("52", "最初电位(V)")] == "vs OC"
    assert dump_ocp[1][2][("49", "顶点电位1")] == "2" and dump_ocp[1][2][("50", "顶点电位2")] == "0.01"
    assert dump_ocp[2][2][("48", "最初电位(V)")] == "2" and dump_ocp[2][2][("61", "最初电位(V)")] == "不使用"


def test_g2_g3_g4_g5_a1_a6_core_regressions():
    # G2: 两段衔接警告 + 关闭化成警告
    p_gap = InsituParams(
        cell_type=CellType.CATHODE, upper=4.5, lower=2.5, current=1e-4,
        charge_points=[3.0, 4.0], discharge_points=[4.4, 3.0], do_formation=False,
    )
    warns = insitu_warnings(p_gap)
    assert any("高于第一段" in w for w in warns)
    assert any("已关闭化成循环" in w for w in warns)

    p_gap_an = InsituParams(
        cell_type=CellType.ANODE, upper=3.0, lower=0.01, current=1e-4,
        discharge_points=[2.0, 0.5], charge_points=[0.2, 2.0], do_formation=True,
    )
    assert any("低于第一段" in w for w in insitu_warnings(p_gap_an))

    # G3: nan / inf 拦截
    for bad_val in (float("nan"), float("inf"), float("-inf")):
        p_nf = InsituParams(
            cell_type=CellType.CATHODE, upper=4.5, lower=2.5, current=1e-4,
            charge_points=[3.5], discharge_points=[3.0], f_low=bad_val,
        )
        assert any("有限" in e for e in validate_insitu(p_nf))
        with pytest.raises(ValueError):
            chi_macro.render_insitu(build_insitu_steps(p_nf), p_nf)
        p_cv_nf = CVParams(cell_type=CellType.ANODE, upper=2.0, lower=0.01, qt=bad_val)
        assert any("有限" in e for e in validate_cv(p_cv_nf))

    # G4: CHI 电流 < 1e-6 A 必须用定点小数，不能有科学计数法
    p_tiny = InsituParams(
        cell_type=CellType.CATHODE, upper=4.5, lower=2.5, current=1e-7,
        charge_points=[3.5], discharge_points=[3.0], folder=r"C:\chi\tiny",
    )
    mcr_tiny = chi_macro.render_insitu(build_insitu_steps(p_tiny), p_tiny)
    assert "ic=0.0000001\r\nia=0.0000001\r\n" in mcr_tiny
    assert "1e-7" not in mcr_tiny.lower() and "1e-07" not in mcr_tiny.lower()
    # A1: 以 end\r\n 结尾
    assert mcr_tiny.endswith("\r\nend\r\n")

    # G5: 负电位标签用 N 前缀
    p_neg = InsituParams(
        cell_type=CellType.CATHODE, upper=1.0, lower=-0.5, current=1e-4,
        charge_points=[-0.1, 0.5], discharge_points=[0.2, -0.5],
        formation_eis="cutoff", folder=r"C:\chi\neg",
    )
    names = [s.filename for s in build_insitu_steps(p_neg)]
    assert names == [
        "E01_OCP", "P02_FC1000", "E03_FC1000", "P04_FDN500", "E05_FDN500",
        "P06_CN100", "E07_CN100", "P08_C500", "E09_C500",
        "P10_D200", "E11_D200", "P12_DN500", "E13_DN500",
    ]

    # A6: CHI CV 上下限间隔 < 0.01 V 报错
    p_narrow = CVParams(cell_type=CellType.CATHODE, upper=2.005, lower=2.0, folder=r"C:\chi\narrow")
    assert any("0.01 V" in e for e in chi_macro.validate_chi_cv(p_narrow))
    with pytest.raises(ValueError, match="0.01 V"):
        chi_macro.render_cv(build_cv_steps(p_narrow), p_narrow)


# ------------------------------------------------------------------ Acceptance 1–3
def test_acceptance_1_chi_cathode_vs_reference():
    ref_file = _ref_dir("chi", "macros") / "insitu_eis_LFP_fixed.mcr"
    p = InsituParams(
        cell_type=CellType.CATHODE,
        upper=4.5,
        lower=2.5,
        current=4.5e-5,
        charge_points=[3.0, 3.5, 3.55, 3.6, 3.7, 4.0, 4.1, 4.15, 4.2, 4.5],
        discharge_points=[4.0, 3.95, 3.9, 3.8, 3.7, 3.6, 3.5, 3.4, 3.0, 2.5],
        formation_eis="cutoff",
        n_ocp_eis=2,
        f_low=0.1,
        qt=0,
        folder=r"E:\sby\R-LFP\20251219-6-insitu_eis\EIS_after_cv",
    )
    our_text = chi_macro.render_insitu(build_insitu_steps(p), p)
    ref_text = ref_file.read_text(encoding="ascii")

    our_blocks = _parse_chi_blocks(our_text)
    ref_blocks = [
        b for b in _parse_chi_blocks(ref_text)
        if not any(ln in ("save=P03_D2500", "save=E04_D2500") for ln in b)
    ]
    assert len(our_blocks) == len(ref_blocks)
    for i, (bo, br) in enumerate(zip(our_blocks, ref_blocks)):
        assert [_norm_chi_cmd(x) for x in bo] == [_norm_chi_cmd(x) for x in br], f"块 #{i} 不一致"


def test_acceptance_2_donghua_anode_vs_reference():
    ref_file = _ref_dir("donghua") / "InsituEIS_graphite_volt_new.xml"
    p = InsituParams(
        cell_type=CellType.ANODE,
        upper=3.0,
        lower=0.01,
        current=1e-4,
        discharge_points=[2.0, 1.8, 1.6, 1.4, 1.2, 1.0, 0.8, 0.6, 0.5, 0.4, 0.3, 0.2, 0.1, 0.05, 0.01],
        charge_points=[0.01, 0.05, 0.10, 0.2, 0.3, 0.4, 0.5, 0.6, 0.8, 1.0, 1.2, 1.4, 1.6, 1.8, 2.0, 2.5, 3.0],
        formation_eis="ocp",
        n_ocp_eis=1,
        f_low=0.1,
    )
    our_xml = donghua_xml.render_insitu_xml(build_insitu_steps(p), p)
    d_our = _dump_donghua_steps(our_xml)
    d_ref = _dump_donghua_steps(ref_file.read_bytes())

    assert len(d_our) == len(d_ref) == 72
    prio_anomalies = 0
    for idx, ((do, eo, po), (dr, er, pr)) in enumerate(zip(d_our, d_ref)):
        assert (do, eo) == (dr, er), f"节点 #{idx} 结构不一致"
        assert set(po) == set(pr), f"节点 #{idx} 参数集合不一致"
        for k in po:
            if k[0] == "10":                    # 持续时间(s)（参考中化成放电为 720000，其余 72000）
                continue
            if k[0] == "165" and po[k] == "电压" and pr[k] == "时间":
                prio_anomalies += 1             # 参考文件中有一处误设为“时间”的异常，我方恒为“电压”
                continue
            assert _norm_xml_val(po[k]) == _norm_xml_val(pr[k]), f"节点 #{idx} {eo} {k}: {po[k]!r} != {pr[k]!r}"
    assert prio_anomalies == 1


def test_acceptance_3_cv_chi_and_donghua_vs_reference():
    chi_macros, dh_ref = _ref_dir("chi", "macros"), _ref_dir("donghua")

    # 3a: CHI ANODE CV vs cv_anode.mcr（忽略文件名与参考中省略的默认 si=0.001）
    p_chi = CVParams(
        cell_type=CellType.ANODE,
        upper=2.0,
        lower=0.01,
        folder=r"E:\JTY\25.2.18\SG2\CV",
    )
    our_mcr = chi_macro.render_cv(build_cv_steps(p_chi), p_chi)
    ref_mcr = (chi_macros / "cv_anode.mcr").read_text(encoding="ascii")
    b_our = _parse_chi_blocks(our_mcr)
    b_ref = _parse_chi_blocks(ref_mcr)
    assert len(b_our) == len(b_ref)
    for i, (bo, br) in enumerate(zip(b_our, b_ref)):
        no = [_norm_chi_cmd(x) for x in bo if x != "si=0.001"]
        nr = [_norm_chi_cmd(x) for x in br]
        assert no == nr, f"CHI CV 块 #{i} 不一致"
    assert "si=0.001" in b_our[2]

    # 3b: Donghua ANODE CV vs cv_graphite.xml（设 qt=10）
    ref_xml = (dh_ref / "cv_graphite.xml").read_bytes()
    d_ref = _dump_donghua_steps(ref_xml)

    # 默认 end=0.01：所有生效参数完全一致（ParamId=51 在 ParamId=62="不使用" 时不生效）
    p_dh_default = CVParams(cell_type=CellType.ANODE, upper=2.0, lower=0.01, qt=10)
    d_our_def = _dump_donghua_steps(donghua_xml.render_cv_xml(build_cv_steps(p_dh_default), p_dh_default))
    assert len(d_our_def) == len(d_ref) == 7
    for idx, ((do, eo, po), (dr, er, pr)) in enumerate(zip(d_our_def, d_ref)):
        assert (do, eo) == (dr, er)
        assert set(po) == set(pr)
        for k in po:
            if k[0] == "51" and po.get(("62", "最终电位(V)")) == "不使用" and pr.get(("62", "最终电位(V)")) == "不使用":
                continue
            assert _norm_xml_val(po[k]) == _norm_xml_val(pr[k]), f"DH CV 节点 #{idx} {k}: {po[k]!r} != {pr[k]!r}"

    # 显式传入 end=2.0：连停用字段 ParamId=51 也与参考 100% 逐项一致
    p_dh_exact = CVParams(cell_type=CellType.ANODE, upper=2.0, lower=0.01, end=2.0, qt=10)
    d_our_exact = _dump_donghua_steps(donghua_xml.render_cv_xml(build_cv_steps(p_dh_exact), p_dh_exact))
    for idx, ((do, eo, po), (dr, er, pr)) in enumerate(zip(d_our_exact, d_ref)):
        assert (do, eo) == (dr, er)
        for k in po:
            assert _norm_xml_val(po[k]) == _norm_xml_val(pr[k]), f"DH CV exact 节点 #{idx} {k}"
