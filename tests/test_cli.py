# -*- coding: utf-8 -*-
"""ECSuite CLI（ecsuite.cli / python -m ecsuite）测试。全部使用合成数据。"""
import json
import math
import os
import subprocess
import sys
import zipfile
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from conftest import make_cv_excel, make_eis_excel, zarc
from ecsuite import cli
from ecsuite.core import diffusion as diffusion_core
from ecsuite.core.cycler import CellData, StepInfo
from ecsuite.core.cycler.analysis import CellSettings, cycle_summary
from ecsuite.core.eisfit.circuit import Spectrum, parse_cdc
from ecsuite.core.eisfit.fit import FitResult, fit_spectrum

REPO_ROOT = Path(__file__).resolve().parent.parent


def _run_cli(capsys, argv):
    """直接调用 cli.main 并解析 stdout 的完整 JSON。"""
    rc = cli.main(argv)
    out = capsys.readouterr()
    data = json.loads(out.out)
    assert out.out.endswith("\n")
    return rc, data, out.err


def _make_chi_cv_txt(path: Path, scan_rate: float = 0.001, n_pts: int = 40) -> Path:
    e_up = np.linspace(0.0, 1.0, n_pts // 2)
    e_dn = np.linspace(1.0, 0.0, n_pts // 2)
    e = np.concatenate([e_up, e_dn])
    i_up = 1e-4 * np.sqrt(scan_rate / 0.001) * np.exp(-((e_up - 0.6) / 0.15) ** 2) + 1e-6
    i_dn = -0.8e-4 * np.sqrt(scan_rate / 0.001) * np.exp(-((e_dn - 0.4) / 0.15) ** 2) - 1e-6
    cur = np.concatenate([i_up, i_dn])
    lines = [
        "Oct. 28, 2024 19:30:57",
        "Cyclic Voltammetry",
        "Instrument Model: CHI660E",
        "Init E (V) = 0",
        "High E (V) = 1",
        "Low E (V) = 0",
        f"Scan Rate (V/s) = {scan_rate}",
        "Segment = 2",
        "Sample Interval (V) = 0.001",
        "",
        "Potential/V, Current/A",
    ]
    lines.extend(f"{ev:.6f}, {iv:.6e}" for ev, iv in zip(e, cur))
    path.write_bytes(("\r\n".join(lines) + "\r\n").encode("ascii"))
    return path


def _make_chi_eis_txt(path: Path, voltage: float = 3.5, r1: float = 30.0) -> Path:
    f = np.logspace(5, -1, 16)
    z = zarc(f, 2.5, r1, 2e-4, 50.0, 0.3)
    lines = [
        "Oct. 28, 2024 19:30:57",
        "A.C. Impedance",
        "Instrument Model: CHI660E",
        f"Init E (V) = {voltage}",
        "High Frequency (Hz) = 100000",
        "Low Frequency (Hz) = 0.1",
        "Amplitude (V) = 0.005",
        "",
        "Freq/Hz, Z'/ohm, Z\"/ohm, Z/ohm, Phase/deg",
    ]
    for freq, zr, zi in zip(f, z.real, z.imag):
        lines.append(f"{freq:.6e}, {zr:.6e}, {zi:.6e}, {abs(zr + 1j * zi):.6e}, {math.degrees(math.atan2(zi, zr)):.4f}")
    path.write_bytes(("\r\n".join(lines) + "\r\n").encode("ascii"))
    return path


def _make_three_col_eis(path: Path, r0=2.5, r1=35.0, r2=60.0, n_freq=25) -> Path:
    f = np.logspace(5, -1, n_freq)
    z = zarc(f, r0, r1, 2e-4, r2, 0.3)
    np.savetxt(path, np.column_stack([f, z.real, z.imag]), fmt="%.8g", delimiter="\t")
    return path


def _make_synthetic_cell(path: Path, mass_g: float = 0.002) -> CellData:
    t, st, v, cur, q, eng, step = [], [], [], [], [], [], []
    steps = []
    cur_t = 0.0

    def add_step(kind, v_arr, q_arr, i_val, dt=10.0, rate=0.1):
        nonlocal cur_t
        v_arr = np.asarray(v_arr, float)
        q_arr = np.asarray(q_arr, float)
        n = len(v_arr)
        first = len(t)
        st_arr = np.arange(1, n + 1) * dt
        e_arr = np.concatenate([[0.0], np.cumsum(np.abs(np.diff(q_arr)) * (v_arr[1:] + v_arr[:-1]) / 2.0)])
        sign = 1.0 if kind == "charge" else (-1.0 if kind == "discharge" else 0.0)
        t.extend((cur_t + st_arr).tolist())
        st.extend(st_arr.tolist())
        v.extend(v_arr.tolist())
        cur.extend([sign * abs(i_val)] * n)
        q.extend(q_arr.tolist())
        eng.extend(e_arr.tolist())
        step.extend([len(steps)] * n)
        steps.append(StepInfo(len(steps), kind, kind, first_row=first, last_row=first + n - 1, set_rate_C=rate))
        cur_t += n * dt

    for cap_d, cap_c in ((0.50, 0.45), (0.44, 0.43), (0.42, 0.415)):
        vd = np.linspace(1.0, 0.01, 40)
        vc = np.linspace(0.01, 1.0, 40)
        add_step("discharge", vd, np.linspace(0.0, cap_d, 40), 0.1, rate=0.1)
        add_step("rest", np.full(4, 0.01), np.zeros(4), 0.0)
        add_step("charge", vc, np.linspace(0.0, cap_c, 40), 0.1, rate=0.1)
        add_step("rest", np.full(4, 1.0), np.zeros(4), 0.0)

    return CellData(
        name=path.stem,
        path=str(path),
        source="land",
        time_s=np.array(t),
        step_time_s=np.array(st),
        voltage_V=np.array(v),
        current_mA=np.array(cur),
        capacity_mAh=np.array(q),
        energy_mWh=np.array(eng),
        step=np.array(step, dtype=np.int64),
        steps=steps,
        mass_g=mass_g,
        mass_source="file",
        nominal_mAh_g=372.0,
        info={"仪器": "蓝电"},
    )


def _make_small_eis_excel(path: Path, n_freq: int = 12) -> Path:
    f = np.logspace(5, -1, n_freq)
    voltages = [3.0, 3.0, 3.2, 3.6, 4.0, 3.6, 3.2]
    rows = []
    for k, v in enumerate(voltages, 1):
        z = zarc(f, 2.5, 20 + 2 * k, 2e-4, 40 + 3 * k, 0.3)
        rows.append([f"Segment{k}(EIS(恒电位))", None, None, None, None])
        rows.append(["Freq(Hz)", "Zre(Ω)", "Zim(Ω)", "E(V)", "Time(s)"])
        for i in range(n_freq):
            rows.append([f[i], z.real[i], z.imag[i], v, 0.5 * i])
    pd.DataFrame(rows).to_excel(path, header=False, index=False, sheet_name="EIS")
    return path


# ------------------------------------------------------------------ 1. schema / inspect
def test_schema_full_and_single(capsys):
    rc, data, _ = _run_cli(capsys, ["schema"])
    assert rc == 0 and data["ok"] is True
    res = data["result"]
    for name in ("schema", "inspect", "cv", "diffusion", "eis-split", "eis-drt", "drt", "fit", "cycler", "method"):
        assert name in res["commands"]
        assert res["commands"][name]["example"]
    assert "custom" not in {t["key"] for t in res["fit_templates"]}
    gitt_names = {f["name"] for f in res["gitt_params"]}
    assert "mass_g" not in gitt_names and "area_cm2" not in gitt_names
    assert {"insitu", "cv", "battery"} == set(res["method_params"].keys())
    assert "0" in res["exit_codes"] and "1" in res["exit_codes"] and "2" in res["exit_codes"]

    rc2, data2, _ = _run_cli(capsys, ["schema", "fit"])
    assert rc2 == 0 and data2["result"]["command"]["name"] == "fit"
    assert "fit_templates" in data2["result"]

    rc3, data3, _ = _run_cli(capsys, ["schema", "no_such_cmd", "--ascii"])
    assert rc3 == 2 and data3["ok"] is False and data3["error"]["type"] == "InvalidArgs"


def test_inspect_various_and_all_missing(tmp_path, capsys):
    eis_xlsx = _make_small_eis_excel(tmp_path / "eis.xlsx")
    cv_xlsx = make_cv_excel(tmp_path / "cv.xlsx", n_seg=2)
    chi_cv = _make_chi_cv_txt(tmp_path / "chi_cv.txt")
    chi_eis = _make_chi_eis_txt(tmp_path / "E01_OCP.txt")
    three_col = _make_three_col_eis(tmp_path / "spec.txt")
    chi_dir = tmp_path / "chi_dir"
    chi_dir.mkdir()
    _make_chi_eis_txt(chi_dir / "E01_OCP.txt", 3.0)
    _make_chi_eis_txt(chi_dir / "E02_C3500.txt", 3.5)

    rc, data, _ = _run_cli(
        capsys,
        ["inspect", str(eis_xlsx), str(cv_xlsx), str(chi_cv), str(chi_eis), str(three_col), str(chi_dir)],
    )
    assert rc == 0 and data["ok"] is True
    types = [it["type"] for it in data["result"]["items"]]
    assert types == ["donghua_eis", "donghua_cv", "chi_cv", "chi_eis", "three_col_eis", "chi_eis_folder"]

    rc_bad, bad, _ = _run_cli(capsys, ["inspect", str(tmp_path / "missing.xlsx")])
    assert rc_bad == 1 and bad["ok"] is False
    assert bad["result"]["items"][0]["error"]["type"] == "FileNotFound"


# ------------------------------------------------------------------ 2. cv & diffusion
def test_cv_single_multi_and_diffusion_exact(tmp_path, capsys):
    cv_xlsx = make_cv_excel(tmp_path / "dh_cv.xlsx", n_seg=3)
    out_dir = tmp_path / "cv_out"
    rc, data, _ = _run_cli(capsys, ["cv", str(cv_xlsx), "-o", str(out_dir), "--no-figures"])
    assert rc == 0 and data["ok"] is True
    res = data["result"]
    assert res["segments"] == 3
    assert Path(res["zip_path"]).is_file()
    extrema = Path(res["extrema_path"])
    assert extrema.is_file()
    assert len(res["extrema_rows"]) == 3

    # 多个辰华 CV 合并
    c1 = _make_chi_cv_txt(tmp_path / "cv_1.txt", scan_rate=0.0005)
    c2 = _make_chi_cv_txt(tmp_path / "cv_2.txt", scan_rate=0.001)
    out_multi = tmp_path / "cv_multi"
    rc_m, data_m, _ = _run_cli(capsys, ["cv", str(c1), str(c2), "-o", str(out_multi), "--no-figures"])
    assert rc_m == 0 and data_m["result"]["diffusion_v"] and data_m["result"]["diffusion_seg"]

    # diffusion 数值与 core.calc_diffusion 完全一致
    diff_out = tmp_path / "diff_out"
    rc_d, data_d, _ = _run_cli(
        capsys,
        [
            "diffusion", str(extrema),
            "--v", "0.1", "0.2", "0.3",
            "--seg", "1", "2", "3",
            "--n", "1", "--area", "1.13", "--conc", "0.02",
            "-o", str(diff_out),
        ],
    )
    assert rc_d == 0 and data_d["ok"] is True
    core_res = diffusion_core.calc_diffusion(extrema, "0.1 0.2 0.3", "1 2 3", "1", "1.13", "0.02")
    assert data_d["result"]["anodic"]["D"] == pytest.approx(core_res.pos.D, rel=1e-12)
    assert data_d["result"]["cathodic"]["D"] == pytest.approx(core_res.neg.D, rel=1e-12)
    assert data_d["result"]["anodic"]["r2"] > 0.99
    assert Path(data_d["result"]["figure_path"]).is_file()


# ------------------------------------------------------------------ 3. eis-split, drt, eis-drt
def test_eis_split_drt_and_eis_drt(tmp_path, capsys):
    eis_xlsx = _make_small_eis_excel(tmp_path / "insitu.xlsx", n_freq=10)
    raw_bytes = eis_xlsx.read_bytes()
    split_out = tmp_path / "split_out"

    rc, data, _ = _run_cli(capsys, ["eis-split", str(eis_xlsx), "-o", str(split_out), "--initial", "2", "--only-three"])
    assert rc == 0 and data["ok"] is True
    assert data["result"]["count"] == 7
    drt_dir = Path(data["result"]["drt_dir"])
    assert (drt_dir / "drt_manifest.json").is_file()
    assert Path(data["result"]["zip_path"]).is_file()

    # 覆盖保护：未给 --overwrite 时拒绝且不破坏旧目录
    rc_ex, data_ex, _ = _run_cli(capsys, ["eis-split", str(eis_xlsx), "-o", str(split_out), "--initial", "2"])
    assert rc_ex == 1 and data_ex["error"]["type"] == "OutputExists"
    assert (drt_dir / "drt_manifest.json").is_file()

    # --overwrite 允许覆盖
    rc_ov, data_ov, _ = _run_cli(
        capsys, ["eis-split", str(eis_xlsx), "-o", str(split_out), "--initial", "2", "--overwrite"]
    )
    assert rc_ov == 0 and data_ov["ok"] is True
    assert eis_xlsx.read_bytes() == raw_bytes

    # --part 合并两份（同时测试与 INPUT 互斥）
    part2 = _make_small_eis_excel(tmp_path / "insitu_p2.xlsx", n_freq=10)
    rc_part_err, data_part_err, _ = _run_cli(
        capsys,
        ["eis-split", str(eis_xlsx), "--part", str(part2), "0", "charge", "-o", str(tmp_path / "part_out")],
    )
    assert rc_part_err == 2 and data_part_err["error"]["type"] == "InvalidArgs"
    rc_part, data_part, _ = _run_cli(
        capsys,
        [
            "eis-split",
            "--part", str(eis_xlsx), "2", "auto",
            "--part", str(part2), "0", "auto",
            "-o", str(tmp_path / "part_out"),
        ],
    )
    assert rc_part == 0 and data_part["result"]["count"] == 14

    # drt（使用只含 2 条谱的清单目录加速）
    mini_drt_in = tmp_path / "mini_drt_in"
    (mini_drt_in / "initial").mkdir(parents=True)
    _make_three_col_eis(mini_drt_in / "initial" / "001_initial_3.0000V.txt", n_freq=15)
    _make_three_col_eis(mini_drt_in / "initial" / "002_initial_3.1000V.txt", n_freq=15)
    (mini_drt_in / "drt_manifest.json").write_text(
        json.dumps(
            {
                "source": "mini",
                "items": [
                    {"index": 1, "group": "initial", "voltage": 3.0, "file": "initial/001_initial_3.0000V.txt"},
                    {"index": 2, "group": "initial", "voltage": 3.1, "file": "initial/002_initial_3.1000V.txt"},
                ],
            }
        ),
        encoding="utf-8",
    )
    drt_out = tmp_path / "drt_out"
    rc_drt, data_drt, _ = _run_cli(
        capsys, ["drt", str(mini_drt_in), "-o", str(drt_out), "--set", "lambda_reg=0.001", "--no-origin"]
    )
    assert rc_drt == 0 and data_drt["result"]["ok_count"] == 2
    assert data_drt["result"]["recursive"] is True
    assert data_drt["result"]["insitu_summary"] is True
    assert Path(data_drt["result"]["zip_path"]).is_file()

    # eis-drt（辰华 2 条谱文件夹）
    chi_dir = tmp_path / "chi_eis_dir"
    chi_dir.mkdir()
    _make_chi_eis_txt(chi_dir / "E01_OCP.txt", 3.0, r1=25.0)
    _make_chi_eis_txt(chi_dir / "E02_C3500.txt", 3.5, r1=30.0)
    eis_drt_out = tmp_path / "eis_drt_out"
    rc_ed, data_ed, _ = _run_cli(
        capsys, ["eis-drt", str(chi_dir), "-o", str(eis_drt_out), "--initial", "1", "--no-origin"]
    )
    assert rc_ed == 0 and data_ed["result"]["ok_count"] == 2
    assert Path(data_ed["result"]["zip_path"]).is_file()


# ------------------------------------------------------------------ 4. fit（含数值对照 + 弧顺序反转测试）
def test_fit_matches_core_and_reversed_arc_aliases(tmp_path, capsys):
    spec_path = _make_three_col_eis(tmp_path / "fit_spec.txt", r0=3.0, r1=25.0, r2=55.0, n_freq=25)
    raw_bytes = spec_path.read_bytes()
    out_dir = tmp_path / "fit_out"

    rc, data, _ = _run_cli(
        capsys,
        ["fit", str(spec_path), "--circuit", "double_wo", "--fix", "R1=3.0", "-o", str(out_dir), "--no-origin"],
    )
    assert rc == 0 and data["ok"] is True
    assert Path(data["result"]["zip_path"]).is_file()
    item = data["result"]["spectra"][0]

    # 直接调用 core 对照数值
    arr = np.loadtxt(spec_path)
    core_sp = Spectrum(name="fit_spec", freq=arr[:, 0], z=arr[:, 1] + 1j * arr[:, 2])
    core_res = fit_spectrum(core_sp, "double_wo", fixed={"R1": 3.0})
    assert item["resistances"]["Rs"]["value"] == pytest.approx(core_res.params["R1"], rel=1e-10)
    for pname, alias in core_res.aliases.items():
        assert item["resistances"][alias]["value"] == pytest.approx(core_res.params[pname], rel=1e-10)
    assert spec_path.read_bytes() == raw_bytes

    # 弧顺序相反时 resistances 仍按该电阻所在弧取 f_c 与 C_eff
    circ = parse_cdc("R(QR)(Q(RWo))")
    fake = FitResult(
        circuit=circ,
        template_key="double_wo",
        params={"R1": 2.0, "CPE1-T": 1e-3, "CPE1-P": 0.9, "R2": 50.0,
                "CPE2-T": 1e-5, "CPE2-P": 0.9, "R3": 20.0,
                "Wo1-R": 10.0, "Wo1-T": 1.0, "Wo1-P": 0.5},
        stderr={n: 0.1 for n in circ.param_names},
        stderr_pct={n: 1.0 for n in circ.param_names},
        ci95={n: (0.0, 1.0) for n in circ.param_names},
        corr_matrix=np.eye(circ.n_params),
        chi2=1e-4, wss=1e-3, aicc=-10.0, dof=10, n_used=20,
        mask=np.ones(20, bool),
        residual_real_pct=np.zeros(20), residual_imag_pct=np.zeros(20),
        freq_fit=np.ones(20), z_fit=np.ones(20, complex),
        freq_smooth=np.ones(20), z_smooth=np.ones(20, complex),
        derived={"C_eff1": 1.11e-3, "f_c1": 12.3, "C_eff2": 2.22e-5, "f_c2": 3456.0},
        fixed={}, weighting="modulus", seed_index=0, arc_split=None, status="成功",
        aliases={"R1": "Rs", "R2": "Rct", "R3": "Rsei"},
    )
    r_map = cli._build_fit_resistances(fake)
    assert r_map["Rsei"]["param"] == "R3"
    assert r_map["Rsei"]["f_c"] == pytest.approx(3456.0)
    assert r_map["Rsei"]["C_eff"] == pytest.approx(2.22e-5)
    assert r_map["Rct"]["param"] == "R2"
    assert r_map["Rct"]["f_c"] == pytest.approx(12.3)
    assert r_map["Rct"]["C_eff"] == pytest.approx(1.11e-3)
    assert r_map["Rs"]["f_c"] is None and r_map["Rs"]["C_eff"] is None

    # 全部拟合失败时 ok=False、退出码 1，但 result 仍然返回
    import ecsuite.core.eisfit.batch as batch_mod
    fake_fail = FitResult(
        circuit=circ, template_key="double_wo",
        params={n: float("nan") for n in circ.param_names},
        stderr={n: float("nan") for n in circ.param_names},
        stderr_pct={n: float("nan") for n in circ.param_names},
        ci95={n: (float("nan"), float("nan")) for n in circ.param_names},
        corr_matrix=np.eye(circ.n_params),
        chi2=float("nan"), wss=float("nan"), aicc=float("inf"), dof=0, n_used=0,
        mask=np.zeros(2, bool),
        residual_real_pct=np.zeros(2), residual_imag_pct=np.zeros(2),
        freq_fit=np.ones(2), z_fit=np.ones(2, complex),
        freq_smooth=np.ones(2), z_smooth=np.ones(2, complex),
        derived={}, fixed={}, weighting="modulus", seed_index=0, arc_split=None,
        status="失败", warnings=["模拟失败"],
    )
    orig_run_batch = batch_mod.run_batch
    try:
        batch_mod.run_batch = lambda *a, **kw: [fake_fail]
        rc_fail, data_fail, _ = _run_cli(capsys, ["fit", str(spec_path), "--circuit", "double_wo", "--quiet"])
    finally:
        batch_mod.run_batch = orig_run_batch
    assert rc_fail == 1 and data_fail["ok"] is False
    assert data_fail["error"]["type"] == "AllFitsFailed"
    assert data_fail["result"]["status_counts"]["失败"] == 1


# ------------------------------------------------------------------ 5. cycler（数值对照 + mass_source）
def test_cycler_matches_core_and_manual_mass(tmp_path, capsys, monkeypatch):
    dummy = tmp_path / "cell.cex"
    dummy.write_bytes(b"synthetic-cex")
    cell_obj = _make_synthetic_cell(dummy, mass_g=0.002)

    import ecsuite.core.cycler as cycler_pkg
    monkeypatch.setattr(cycler_pkg, "load_cell", lambda p: _make_synthetic_cell(Path(p), mass_g=0.002))

    out_dir = tmp_path / "cyc_out"
    rc, data, _ = _run_cli(
        capsys,
        ["cycler", str(dummy), "--mass-mg", "4.0", "--cycles", "1,2", "--per-cycle", "-o", str(out_dir), "--no-origin"],
    )
    assert rc == 0 and data["ok"] is True
    fitem = data["result"]["files"][0]
    assert fitem["mass_source"] == "manual"
    assert fitem["overview"]["活性物质质量 (mg)"] == pytest.approx(4.0)
    assert len(fitem["per_cycle"]) == 3
    assert Path(data["result"]["zip_path"]).is_file()
    with zipfile.ZipFile(data["result"]["zip_path"]) as zf:
        settings_txt = zf.read(next(n for n in zf.namelist() if n.endswith("设置.txt"))).decode("utf-8-sig")
        assert "手动" in settings_txt

    core_df = cycle_summary(cell_obj, CellSettings(name=cell_obj.name, mass_g=0.004, nominal_mAh_g=372.0))
    assert fitem["overview"]["首圈库仑效率 (%)"] == pytest.approx(float(core_df["ce"].iloc[0]), rel=1e-12)
    assert dummy.read_bytes() == b"synthetic-cex"


# ------------------------------------------------------------------ 6. method
def test_method_insitu_cv_battery_and_dry_run(tmp_path, capsys):
    # insitu (donghua default cp_time_limit=720000)
    p_json = tmp_path / "insitu.json"
    p_json.write_text(
        json.dumps({"cell_type": "anode", "upper": 2.0, "lower": 0.01, "current": 0.0001, "discharge_points": [1.0, 0.5]}),
        encoding="utf-8",
    )
    out_dir = tmp_path / "method_out"
    rc, data, _ = _run_cli(capsys, ["method", "insitu", "--instrument", "donghua", "--params", str(p_json), "-o", str(out_dir)])
    assert rc == 0 and data["ok"] is True
    assert Path(data["result"]["file"]).suffix == ".xml"
    assert any("首次使用请在仪器电脑上逐步核对后再启动" in w for w in data["warnings"])
    assert data["result"]["initial_eis_count"] >= 1

    # cv (chi dry-run)
    rc_cv, data_cv, _ = _run_cli(
        capsys,
        ["method", "cv", "--instrument", "chi", "--dry-run", "--set", 'cell_type="cathode"', "--set", "upper=4.3", "--set", "lower=2.5"],
    )
    assert rc_cv == 0 and data_cv["result"]["dry_run"] is True and data_cv["result"]["file"] is None

    # battery (neware)
    rc_bat, data_bat, _ = _run_cli(
        capsys,
        [
            "method", "battery", "--instrument", "neware", "-o", str(out_dir),
            "--set", "mass_mg=2.5", "--set", "spec_cap=372", "--set", 'name="TEST01"',
        ],
    )
    assert rc_bat == 0 and Path(data_bat["result"]["file"]).suffix == ".xml"
    assert data_bat["result"]["estimated_hours"] > 0

    # battery (land rejects gitt)
    rc_bad, data_bad, _ = _run_cli(
        capsys, ["method", "battery", "--instrument", "land", "--dry-run", "--set", 'program="gitt"']
    )
    assert rc_bad == 1 and data_bad["error"]["type"] == "InvalidParams"

    # 仪器搭配错误 / 缺必填字段 / 未知字段
    rc_pair, data_pair, _ = _run_cli(capsys, ["method", "battery", "--instrument", "chi", "--dry-run"])
    assert rc_pair == 2 and data_pair["error"]["type"] == "InvalidArgs"
    rc_miss, data_miss, _ = _run_cli(capsys, ["method", "insitu", "--instrument", "chi", "--dry-run"])
    assert rc_miss == 1 and data_miss["error"]["type"] == "InvalidParams"
    assert "upper" in data_miss["error"]["message"]
    rc_unk, data_unk, _ = _run_cli(
        capsys, ["method", "battery", "--instrument", "land", "--dry-run", "--set", "bad_key=1"]
    )
    assert rc_unk == 1 and data_unk["error"]["type"] == "InvalidParams" and "bad_key" in data_unk["error"]["message"]


# ------------------------------------------------------------------ 7. 错误处理、NaN、不覆盖输入、子进程与无 PyQt5
def test_errors_nan_and_output_guards(tmp_path, capsys):
    # 未知命令
    rc, data, _ = _run_cli(capsys, ["unknown-cmd"])
    assert rc == 2 and data["ok"] is False and data["error"]["type"] == "InvalidArgs"

    # 未知字段
    rc, data, _ = _run_cli(capsys, ["drt", str(tmp_path), "-o", str(tmp_path / "o"), "--set", "nope=1"])
    assert rc == 1 and data["error"]["type"] == "InvalidParams" and "nope" in data["error"]["message"]

    # 布尔不能当数字
    rc, data, _ = _run_cli(capsys, ["drt", str(tmp_path), "-o", str(tmp_path / "o"), "--set", "lambda_reg=true"])
    assert rc == 1 and data["error"]["type"] == "InvalidParams"

    # CDC 错误
    spec = _make_three_col_eis(tmp_path / "s.txt")
    rc, data, _ = _run_cli(capsys, ["fit", str(spec), "--circuit", "R(Q"])
    assert rc == 1 and data["error"]["type"] == "InvalidCircuit"

    # auto 模式禁止非共有参数 R3
    rc, data, _ = _run_cli(capsys, ["fit", str(spec), "--circuit", "auto", "--fix", "R3=10"])
    assert rc == 1 and data["error"]["type"] == "InvalidParams"

    # 序号不存在
    rc, data, _ = _run_cli(capsys, ["fit", str(spec), "--select", "99"])
    assert rc == 1 and data["error"]["type"] == "InvalidSelection"

    # 文件不存在
    rc, data, _ = _run_cli(capsys, ["fit", str(tmp_path / "nope.txt")])
    assert rc == 1 and data["error"]["type"] == "FileNotFound"

    # --json-file 与输入文件相同：即使加 --overwrite 也拒绝
    before = spec.read_bytes()
    rc, data, _ = _run_cli(capsys, ["fit", str(spec), "--json-file", str(spec), "--overwrite"])
    assert rc == 1 and data["error"]["type"] == "OutputMatchesInput"
    assert spec.read_bytes() == before

    # 已存在的 --json-file 未加 --overwrite：报错且不覆盖
    jf = tmp_path / "existing.json"
    jf.write_text("KEEP", encoding="utf-8")
    rc, data, _ = _run_cli(capsys, ["schema", "--json-file", str(jf)])
    assert rc == 1 and data["error"]["type"] == "OutputExists"
    assert jf.read_text(encoding="utf-8") == "KEEP"

    # NaN / ±Inf → null
    dumped = json.loads(cli._dump_json({"a": float("nan"), "b": float("inf"), "c": np.float64("-inf")}))
    assert dumped == {"a": None, "b": None, "c": None}


def test_subprocess_clean_json_and_no_pyqt5(tmp_path):
    env = dict(os.environ)
    env["PYTHONIOENCODING"] = "utf-8"

    proc = subprocess.run(
        [sys.executable, "-m", "ecsuite", "schema", "fit"],
        cwd=str(REPO_ROOT),
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=30,
    )
    assert proc.returncode == 0
    payload = json.loads(proc.stdout)
    assert payload["ok"] is True and payload["result"]["command"]["name"] == "fit"

    spec = _make_three_col_eis(tmp_path / "sub_fit.txt", n_freq=15)
    check_code = "\n".join([
        "import sys, io, contextlib",
        "import ecsuite.cli as cli",
        "buf = io.StringIO()",
        "with contextlib.redirect_stdout(buf):",
        "    rc1 = cli.main(['schema'])",
        f"    rc2 = cli.main(['fit', {str(spec)!r}, '--circuit', 'single_arc'])",
        "assert rc1 == 0 and rc2 == 0",
        "bad = [k for k in sys.modules if k == 'PyQt5' or k.startswith('PyQt5.')]",
        "assert not bad, bad",
        "print('NO_PYQT5_OK')",
    ])
    proc2 = subprocess.run(
        [sys.executable, "-c", check_code],
        cwd=str(REPO_ROOT),
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=30,
    )
    assert proc2.returncode == 0, proc2.stderr
    assert "NO_PYQT5_OK" in proc2.stdout


def test_drt_works_without_pyqt5_installed(tmp_path):
    """ecsuite-cli.exe 里没有 PyQt5；pyDRTtools 自带的界面模块会导入它，命令行必须绕开。"""
    data = tmp_path / "in"
    data.mkdir()
    _make_three_col_eis(data / "a.txt", n_freq=25)
    code = "\n".join([
        "import sys",
        "sys.modules['PyQt5'] = None",      # 之后任何 import PyQt5 都会报 ImportError
        "import ecsuite.cli as cli",
        f"raise SystemExit(cli.main(['drt', {str(data)!r}, '-o', {str(tmp_path / 'out')!r}, '--quiet']))",
    ])
    env = dict(os.environ, PYTHONIOENCODING="utf-8")
    proc = subprocess.run([sys.executable, "-c", code], cwd=str(REPO_ROOT), env=env,
                          capture_output=True, text=True, encoding="utf-8", timeout=120)
    payload = json.loads(proc.stdout)
    assert proc.returncode == 0 and payload["result"]["ok_count"] == 1, payload


def test_warnings_are_summarised_at_top_level(tmp_path, capsys, monkeypatch):
    spec = _make_three_col_eis(tmp_path / "a.txt", n_freq=25)
    from ecsuite.core.eisfit import batch

    orig = batch.run_batch

    def with_warning(*a, **k):
        res = orig(*a, **k)
        res[0].warnings.append("测试警告")
        return res

    monkeypatch.setattr(batch, "run_batch", with_warning)
    from ecsuite import cli

    blocker = tmp_path / "file"
    blocker.write_text("x", encoding="utf-8")
    capsys.readouterr()
    # --json-file 的上级是一个文件，写不进去：结果照常输出，但要在 warnings 里说明
    assert cli.main(["fit", str(spec), "--circuit", "single_arc", "--quiet", "--json-file", str(blocker / "r.json")]) == 0
    warnings = json.loads(capsys.readouterr().out)["warnings"]
    assert any("result.spectra[].warnings" in w for w in warnings)
    assert any("--json-file" in w for w in warnings)
