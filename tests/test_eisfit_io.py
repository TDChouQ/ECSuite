# -*- coding: utf-8 -*-
"""任务 E3 测试：数据输入、批量拟合、导出 ZIP、Origin 脚本与真实样本。"""
import hashlib
import io
import os
import sys
import types
import zipfile
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from conftest import make_eis_excel
from test_core import FakeOrigin
from ecsuite.core import eis_split, origin_export, origin_fit_script
from ecsuite.core.eisfit import Spectrum, TEMPLATES, fit_spectrum, parse_cdc
from ecsuite.core.eisfit.batch import FitSettings, run_batch
from ecsuite.core.eisfit.data import load_spectra
from ecsuite.core.eisfit.export import export_results


def _zip_dict(path: Path) -> dict[str, bytes]:
    with zipfile.ZipFile(path) as zf:
        return {name: zf.read(name) for name in zf.namelist()}


def _make_insitu_spectra(n: int = 7) -> list[Spectrum]:
    """合成 7 条原位 EIS 谱（1 条 initial + 3 条 charge + 3 条 discharge），用于批量测试。"""
    circ = parse_cdc("R(QR)(Q(RW))")
    freq = np.logspace(5, -2, 65)
    meta = [
        (1, "initial", 3.00, 20.0, 50.0),
        (2, "charge", 3.40, 22.0, 46.0),
        (3, "charge", 3.80, 24.0, 42.0),
        (4, "charge", 4.20, 26.0, 38.0),
        (5, "discharge", 3.80, 25.0, 44.0),
        (6, "discharge", 3.40, 23.0, 50.0),
        (7, "discharge", 3.00, 21.0, 56.0),
    ][:n]
    spectra: list[Spectrum] = []
    for idx, grp, volt, rsei, rct in meta:
        params = {
            "R1": 3.0 + 0.05 * idx,
            "CPE1-T": 5.0e-6,
            "CPE1-P": 0.88,
            "R2": rsei,
            "CPE2-T": 8.0e-4,
            "CPE2-P": 0.82,
            "R3": rct,
            "W1-σ": 10.0,
        }
        z_clean = circ.impedance(freq, params)
        rng = np.random.default_rng(500 + idx)
        sigma = 0.005 * np.abs(z_clean)
        z_noisy = z_clean + rng.normal(0.0, sigma) + 1j * rng.normal(0.0, sigma)
        spectra.append(
            Spectrum(
                name=f"{idx:03d}_{grp}_{volt:.4f}V",
                freq=freq,
                z=z_noisy,
                index=idx,
                group=grp,
                voltage=volt,
                source="synthetic",
            )
        )
    return spectra


def _write_chi_eis_txt(path: Path, init_e: float = 3.25) -> Path:
    circ = parse_cdc("R(QR)")
    freq = np.logspace(5, -1, 41)
    z = circ.impedance(freq, [4.0, 2e-5, 0.85, 45.0])
    lines = [
        "Oct. 28, 2024   19:30:57",
        "A.C. Impedance",
        "Instrument Model:  CHI660E",
        f"Init E (V) = {init_e}",
        "High Frequency (Hz) = 1e+5",
        "Low Frequency (Hz) = 0.1",
        "Amplitude (V) = 0.005",
        "",
        "Freq/Hz, Z'/ohm, Z\"/ohm, Z/ohm, Phase/deg",
        "",
    ]
    for f, zv in zip(freq, z):
        lines.append(f"{f:.6e}, {zv.real:.6e}, {zv.imag:.6e}, {abs(zv):.6e}, {np.angle(zv, deg=True):.2f}")
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def _write_donghua_txt(path: Path, neg_zim: bool = False) -> Path:
    circ = parse_cdc("R(QR)")
    freq = np.logspace(5, -1, 35)
    lines = []
    for seg_i, volt in enumerate((3.0, 3.2, 3.6, 4.0, 3.6, 3.2), start=1):
        z = circ.impedance(freq, [3.0, 2e-5, 0.86, 30.0 + 5.0 * seg_i])
        lines.append(f"Segment{seg_i}(控制电位EIS)")
        lines.append("Freq(Hz),Zre(Ω),-Zim(Ω),E(V)" if neg_zim else "Freq(Hz),Zre(Ω),Zim(Ω),E(V)")
        for f, zv in zip(freq, z):
            im = -zv.imag if neg_zim else zv.imag
            lines.append(f"{f:.6g},{zv.real:.6g},{im:.6g},{volt:.4f}")
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


# ------------------------------------------------------------------ 1. DRT Origin 脚本逐字节不变
def test_drt_origin_script_byte_identical_after_refactor(tmp_path):
    """重构 origin_export.py 后，默认 DRT Origin 脚本文本与改动前逐字节一致（SHA-256 核对）。"""
    tau = np.logspace(-4, 1, 10)
    recs = [
        dict(index=1, group="initial", voltage=3.0, file="initial/001.txt",
             z_re=[1.0, 2.0, 3.0], z_im=[-0.1, -0.5, -0.2]),
        dict(index=2, group="charge", voltage=3.5, file="charge/002.txt",
             z_re=[1.1, 2.2, 3.3], z_im=[-0.2, -0.6, -0.3]),
    ]
    G = np.arange(20.0).reshape(2, 10)
    data = origin_export.pack_data(recs, tau, G)
    script = origin_export.make_script(data)
    expected_sha256 = "e49ee2f94d334215a52236955353d965ce1042ff22df84aa903bd32c15409fbb"
    assert hashlib.sha256(script.encode("utf-8")).hexdigest() == expected_sha256

    pkg = origin_export.write_origin_package(str(tmp_path), data)
    assert Path(pkg).name == "DRT_Origin.py"
    assert Path(pkg).read_text(encoding="utf-8") == script
    readme = tmp_path / "origin" / "如何在Origin里生成图表.txt"
    assert readme.is_file() and "DRT_Origin.py" in readme.read_text(encoding="utf-8-sig")


# ------------------------------------------------------------------ 2. 数据输入（Spec 4.1）
class TestLoadSpectra:
    def test_load_chi_txt(self, tmp_path):
        p = _write_chi_eis_txt(tmp_path / "chi_eis.txt", init_e=3.25)
        specs = load_spectra(p, log=lambda *_: None)
        assert len(specs) == 1
        sp = specs[0]
        assert sp.name == "chi_eis"
        assert sp.voltage == pytest.approx(3.25)
        assert sp.freq.size == 41
        assert np.all(sp.freq[:-1] >= sp.freq[1:])
        assert np.all(sp.z.imag < 0)

    @pytest.mark.parametrize("neg_header", [False, True])
    def test_load_donghua_xlsx_and_zim_sign(self, tmp_path, neg_header):
        xlsx = make_eis_excel(tmp_path / f"dh_{neg_header}.xlsx", neg_zim_header=neg_header)
        specs = load_spectra(xlsx, log=lambda *_: None, zim_sign="auto", initial_count=2)
        assert len(specs) == 14
        assert [s.group for s in specs] == ["initial"] * 2 + ["charge"] * 6 + ["discharge"] * 6
        assert [s.index for s in specs] == list(range(1, 15))
        # 两种虚部表头经自动判定后均统一为物理符号（容抗虚部为负）
        for sp in specs:
            assert np.all(sp.z.imag < 0)
            assert np.all(sp.freq[:-1] >= sp.freq[1:])

    def test_load_donghua_txt(self, tmp_path):
        p = _write_donghua_txt(tmp_path / "dh.txt", neg_zim=True)
        segs_ref = eis_split.collect_segments(p, initial_count=1, log_fn=lambda *_: None)
        specs = load_spectra(p, log=lambda *_: None, zim_sign="auto", initial_count=1)
        assert len(specs) == 6
        assert [s.group for s in specs] == [s.group for s in segs_ref]
        assert all(np.all(s.z.imag < 0) for s in specs)

    def test_load_three_col_txt_and_csv_and_sign_override(self, tmp_path):
        circ = parse_cdc("R(QR)")
        freq = np.logspace(4, -1, 30)
        z = circ.impedance(freq, [5.0, 2e-5, 0.85, 40.0])

        # 正虚部（-Z''）三列 txt，带表头
        p_pos = tmp_path / "neg_zim.txt"
        arr_pos = np.column_stack([freq, z.real, -z.imag])
        np.savetxt(p_pos, arr_pos, header="f\tZre\t-Zim", comments="", delimiter="\t")

        sp_auto = load_spectra(p_pos, log=lambda *_: None, zim_sign="auto")[0]
        assert np.all(sp_auto.z.imag < 0)
        assert np.allclose(sp_auto.z, z, rtol=1e-6)

        # 强制保持原符号
        sp_keep = load_spectra(p_pos, log=lambda *_: None, zim_sign="keep")[0]
        assert np.all(sp_keep.z.imag > 0)

        # 三列 csv（无表头，物理符号）
        p_csv = tmp_path / "phys.csv"
        np.savetxt(p_csv, np.column_stack([freq, z.real, z.imag]), delimiter=",")
        sp_csv = load_spectra(p_csv, log=lambda *_: None, zim_sign="auto")[0]
        assert np.all(sp_csv.z.imag < 0)
        sp_flip = load_spectra(p_csv, log=lambda *_: None, zim_sign="flip")[0]
        assert np.all(sp_flip.z.imag > 0)

    def test_load_manifest_folder(self, tmp_path):
        xlsx = make_eis_excel(tmp_path / "insitu.xlsx", neg_zim_header=True)
        segs = eis_split.collect_segments(xlsx, initial_count=2, log_fn=lambda *_: None)
        drt_dir = tmp_path / "drt_input"
        eis_split.export_for_drt(segs, drt_dir, log_fn=lambda *_: None)

        specs = load_spectra(drt_dir, log=lambda *_: None)
        assert len(specs) == 14
        assert [s.index for s in specs] == list(range(1, 15))
        assert [s.group for s in specs] == ["initial"] * 2 + ["charge"] * 6 + ["discharge"] * 6
        assert specs[2].voltage == pytest.approx(3.2, abs=2e-4)
        assert all(np.all(s.z.imag < 0) for s in specs)

    def test_load_plain_folder_natural_sort_and_skip_invalid(self, tmp_path):
        folder = tmp_path / "plain"
        folder.mkdir()
        circ = parse_cdc("R(QR)")
        freq = np.logspace(4, -1, 25)
        for num in (10, 2, 1):
            z = circ.impedance(freq, [3.0, 2e-5, 0.85, 20.0 + num])
            np.savetxt(folder / f"spec_{num}.txt", np.column_stack([freq, z.real, z.imag]), delimiter="\t")
        # 放一个无法解析成 EIS 的文本文件和一个子目录，验证跳过无关文件且不递归
        (folder / "notes.txt").write_text("just some notes\n", encoding="utf-8")
        sub = folder / "nested"
        sub.mkdir()
        np.savetxt(sub / "ignored.txt", np.column_stack([freq, z.real, z.imag]), delimiter="\t")

        specs = load_spectra(folder, log=lambda *_: None)
        assert [s.name for s in specs] == ["spec_1", "spec_2", "spec_10"]
        assert [s.index for s in specs] == [1, 2, 3]


# ------------------------------------------------------------------ 3. 批量拟合（Spec 5.1）
class TestBatchFitting:
    def test_run_batch_7_insitu_and_warm_start(self, monkeypatch):
        from ecsuite.core.eisfit import batch as batch_mod

        spectra = _make_insitu_spectra(7)
        recorded_ws: list[object] = []
        orig_fit = batch_mod.fit_spectrum

        def spy_fit(spec, circ, **kwargs):
            recorded_ws.append(kwargs.get("warm_start"))
            return orig_fit(spec, circ, **kwargs)

        monkeypatch.setattr(batch_mod, "fit_spectrum", spy_fit)

        prog_events: list[tuple[int, int]] = []
        logs: list[str] = []
        results = run_batch(
            spectra,
            "double_w",
            settings=FitSettings(weighting="modulus"),
            log=logs.append,
            progress=lambda d, t: prog_events.append((d, t)),
        )

        assert len(results) == 7
        assert all(r.status == "成功" for r in results)
        assert prog_events == [(i, 7) for i in range(8)]

        # 核对同组暖启动传递：
        # 0: initial 第 1 条 -> None
        # 1: charge 第 1 条 -> None；2: charge 第 2 条 -> results[1]；3: charge 第 3 条 -> results[2]
        # 4: discharge 第 1 条 -> None；5: discharge 第 2 条 -> results[4]；6: discharge 第 3 条 -> results[5]
        assert recorded_ws[0] is None
        assert recorded_ws[1] is None
        assert recorded_ws[2] is results[1]
        assert recorded_ws[3] is results[2]
        assert recorded_ws[4] is None
        assert recorded_ws[5] is results[4]
        assert recorded_ws[6] is results[5]

        # 校验主要电阻回收误差 < 3%
        expected_rct = [50.0, 46.0, 42.0, 38.0, 44.0, 50.0, 56.0]
        for res, rct_true in zip(results, expected_rct):
            assert abs(res.params["R3"] - rct_true) / rct_true < 0.03

    def test_run_batch_overrides_and_stop(self):
        spectra = _make_insitu_spectra(5)
        overrides = {
            0: {"fixed": {"R1": 3.05}},
            spectra[1].name: {"weighting": "unit"},
        }
        seen = 0

        def should_stop():
            return seen >= 3

        def on_progress(done, total):
            nonlocal seen
            seen = done

        results = run_batch(
            spectra,
            "double_w",
            overrides=overrides,
            log=lambda *_: None,
            progress=on_progress,
            should_stop=should_stop,
        )
        assert len(results) == 3
        assert results[0].params["R1"] == pytest.approx(3.05)
        assert results[0].stderr["R1"] == 0.0
        assert results[1].weighting == "unit"


# ------------------------------------------------------------------ 4. 导出与 Origin 脚本（Spec 5.2 & 5.3）
class TestExportAndOriginFitScript:
    def test_origin_fit_template_importable_without_running(self):
        assert origin_fit_script.DATA_JSON is None
        assert not hasattr(origin_fit_script, "RESULT")

    def test_export_batch_zip_excel_txt_and_origin(self, tmp_path, monkeypatch):
        spectra = _make_insitu_spectra(4)
        results = run_batch(spectra, "double_w", log=lambda *_: None)
        out_zip = tmp_path / "cellA_EIS拟合.zip"
        logs: list[str] = []

        ret = export_results(
            spectra,
            results,
            out_zip,
            settings=FitSettings(weighting="modulus", zim_sign="auto"),
            origin=True,
            log=logs.append,
        )
        assert ret == out_zip and out_zip.is_file()
        assert any("EIS_Fit_Origin.py" in line for line in logs)

        files = _zip_dict(out_zip)
        root = "cellA_EIS拟合"

        # ZIP 核心结构检查
        assert f"{root}/参数汇总.xlsx" in files
        assert f"{root}/参数汇总.txt" in files
        assert f"{root}/trend/参数趋势.png" in files
        assert f"{root}/origin/EIS_Fit_Origin.py" in files
        assert f"{root}/origin/如何在Origin里生成图表.txt" in files

        # 分组子目录与文件名检查
        assert f"{root}/fits/initial/001_initial_3.0000V_fit.txt" in files
        assert f"{root}/fits/charge/002_charge_3.4000V_fit.txt" in files
        assert f"{root}/figures/initial/001_initial_3.0000V_fit.png" in files
        assert f"{root}/figures/charge/004_charge_4.2000V_fit.png" in files

        # PNG 文件头有效
        assert files[f"{root}/trend/参数趋势.png"].startswith(b"\x89PNG")
        assert files[f"{root}/figures/initial/001_initial_3.0000V_fit.png"].startswith(b"\x89PNG")

        # Excel 三个工作表及列名
        xl = pd.ExcelFile(io.BytesIO(files[f"{root}/参数汇总.xlsx"]))
        assert xl.sheet_names == ["参数", "拟合曲线", "设置"]
        df_param = pd.read_excel(xl, sheet_name="参数")
        assert len(df_param) == 4
        for col in ("序号", "分组", "电位(V)", "文件", "电路", "状态", "χ²", "WSS", "Rs", "Rsei", "Rct", "R1", "R1_误差%", "C_eff1", "f_c1", "提示"):
            assert col in df_param.columns
        df_curves = pd.read_excel(xl, sheet_name="拟合曲线")
        assert df_curves.shape == (65, 4 * 5)
        df_set = pd.read_excel(xl, sheet_name="设置")
        assert set(["电路", "权重", "频率范围", "排除高频感抗点", "虚部符号", "有效电容公式", "程序版本", "导出时间"]).issubset(set(df_set["项目"]))
        ceff_row = df_set.loc[df_set["项目"] == "有效电容公式", "值"].iloc[0]
        assert "Hsu–Mansfeld" in ceff_row
        # 无 C_eff 派生量的电路（如 R(CR)）不写入“有效电容公式”
        from ecsuite.core.eisfit.export import _build_settings_sheet
        spec_rc = Spectrum(name="rc", freq=np.logspace(5, -1, 41), z=parse_cdc("R(CR)").impedance(np.logspace(5, -1, 41), {"R1": 5.0, "C1": 1e-5, "R2": 50.0}))
        res_rc = fit_spectrum(spec_rc, "R(CR)")
        df_set_rc = _build_settings_sheet([res_rc], None)
        assert "有效电容公式" not in set(df_set_rc["项目"])

        # 参数汇总.txt 为 UTF-8 带 BOM、Tab 分隔
        txt_raw = files[f"{root}/参数汇总.txt"]
        assert txt_raw.startswith(b"\xef\xbb\xbf")
        txt_lines = txt_raw.decode("utf-8-sig").splitlines()
        assert len(txt_lines) == 5 and "\t" in txt_lines[0]

        # 单谱拟合文本 8 列
        one_txt = files[f"{root}/fits/initial/001_initial_3.0000V_fit.txt"].decode("utf-8-sig").splitlines()
        assert len(one_txt) == 66
        assert one_txt[0].split("\t") == [
            "f(Hz)", "Z'(Ω)", "-Z''(Ω)", "Z'_fit(Ω)", "-Z''_fit(Ω)", "残差实部(%)", "残差虚部(%)", "是否参与拟合"
        ]

        # Origin 脚本在模拟 originpro 中跑通
        script = files[f"{root}/origin/EIS_Fit_Origin.py"].decode("utf-8")
        assert "@@DATA@@" not in script
        assert "import numpy" not in script
        assert "ecsuite" not in script.split("DATA_JSON")[1]
        readme = files[f"{root}/origin/如何在Origin里生成图表.txt"].decode("utf-8-sig")
        assert "EIS_Fit_Origin.py" in readme and "run -pyf" in readme

        fake = FakeOrigin()
        mod = types.ModuleType("originpro")
        for name in ("new_sheet", "new_graph", "pages", "ocolor"):
            setattr(mod, name, getattr(fake, name))
        monkeypatch.setitem(sys.modules, "originpro", mod)
        ns = {"__name__": "__main__"}
        exec(compile(script, "EIS_Fit_Origin.py", "exec"), ns)
        made = ns["RESULT"]
        assert made["warnings"] == []
        assert "拟合参数" in made["books"] and "拟合曲线" in made["books"]
        assert made["graphs"] == ["Nyquist_fit", "参数趋势"]

        # 验证 Nyquist_fit 图同时包含 4 条实测散点和 4 条拟合线
        ny_graph = next(g for g in fake.graphs if g.lname == "Nyquist_fit")
        assert len(ny_graph[0].plots) == 8
        # originpro 的散点类型是 "s"（没有 "p"，用 "p" 会在真 Origin 里 KeyError）
        assert [p.spec[3] for p in ny_graph[0].plots] == ["s", "l"] * 4
        assert len(ny_graph.layers) == 2

        # 关闭 origin 开关时不输出 origin/ 目录
        out_no_orig = tmp_path / "no_orig.zip"
        export_results(spectra, results, out_no_orig, origin=False, log=lambda *_: None)
        assert not any("/origin/" in n for n in _zip_dict(out_no_orig))

    def test_export_single_without_group_or_voltage(self, tmp_path):
        circ = parse_cdc("R(QR)")
        freq = np.logspace(5, -1, 41)
        z = circ.impedance(freq, [5.0, 2e-5, 0.85, 50.0])
        spec = Spectrum(name="single_sample", freq=freq, z=z, index=1)
        res = fit_spectrum(spec, circ)

        out_zip = tmp_path / "single.zip"
        export_results([spec], [res], out_zip, origin=False, log=lambda *_: None)
        names = set(_zip_dict(out_zip))
        assert "single_EIS拟合/fits/001_single_sample_fit.txt" in names
        assert "single_EIS拟合/figures/001_single_sample_fit.png" in names
        assert not any("/trend/" in n for n in names)

    def test_export_aliases_follow_characteristic_frequency(self, tmp_path):
        """固定参数导致弧反序的结果与正常结果一起导出时，Rsei/Rct 列含义仍一致。"""
        freq = np.logspace(5, -2, 71)
        truth = {
            "R1": 3.0,
            "R2": 20.0, "CPE1-P": 0.9, "CPE1-T": ((1.0 / (2.0 * np.pi * 2000.0)) ** 0.9) / 20.0,
            "R3": 60.0, "CPE2-P": 0.8, "CPE2-T": ((1.0 / (2.0 * np.pi * 20.0)) ** 0.8) / 60.0,
            "Wo1-R": 40.0, "Wo1-T": 20.0, "Wo1-P": 0.5,
        }
        circ = parse_cdc("R(QR)(Q(RWo))")
        z_clean = circ.impedance(freq, truth)
        rng = np.random.default_rng(105)
        sigma = 0.005 * np.abs(z_clean)
        z_noisy = z_clean + rng.normal(0.0, sigma) + 1j * rng.normal(0.0, sigma)
        spec_ok = Spectrum(name="s_ok", freq=freq, z=z_noisy, index=1, group="charge", voltage=3.5)
        spec_rev = Spectrum(name="s_rev", freq=freq, z=z_noisy, index=2, group="charge", voltage=3.6)

        res_ok = fit_spectrum(spec_ok, "double_wo")
        res_rev = fit_spectrum(spec_rev, "double_wo", fixed={"R2": truth["R3"], "CPE1-T": truth["CPE2-T"]})
        assert res_ok.derived["f_c1"] > res_ok.derived["f_c2"]
        assert res_rev.derived["f_c1"] < res_rev.derived["f_c2"]

        zip_path = tmp_path / "alias_export.zip"
        export_results(
            [spec_ok, spec_rev],
            [res_ok, res_rev],
            zip_path,
            settings=FitSettings(weighting="modulus", zim_sign="auto"),
        )
        files = _zip_dict(zip_path)
        xl_name = next(n for n in files if n.endswith("参数汇总.xlsx"))
        df_param = pd.read_excel(io.BytesIO(files[xl_name]), sheet_name="参数")
        assert len(df_param) == 2
        for v in df_param["Rsei"]:
            assert abs(v - 20.0) / 20.0 < 0.15
        for v in df_param["Rct"]:
            assert abs(v - 60.0) / 60.0 < 0.15


# ------------------------------------------------------------------ 5. 真实样本测试（需 ECSUITE_SAMPLES）
def _samples_dir() -> Path:
    raw = os.environ.get("ECSUITE_SAMPLES", "")
    if not raw or not Path(raw).is_dir():
        pytest.skip("未设置 ECSUITE_SAMPLES 环境变量或目录不存在，跳过真实样本测试。")
    return Path(raw)


class TestRealSamples:
    def test_real_chi_sample_auto_fit(self):
        samples = _samples_dir()
        chi_path = samples / "chi_eis_sample_0.txt"
        if not chi_path.is_file():
            pytest.skip(f"缺少真实样本文件：{chi_path}")

        specs = load_spectra(chi_path, log=lambda *_: None)
        assert len(specs) == 1
        res = fit_spectrum(specs[0], "auto")
        amap = res.aliases or (TEMPLATES[res.template_key].aliases if res.template_key in TEMPLATES else {})
        rev = {v: k for k, v in amap.items()}
        rs = res.params.get(rev.get("Rs", "R1"), float("nan"))
        rct = res.params.get(rev.get("Rct", "R2"), float("nan"))
        print(
            f"\n[真实样本 CHI] {chi_path.name}: 电路={res.circuit.normalized_cdc} "
            f"状态={res.status} Rs={rs:.3f} Ω Rct={rct:.3f} Ω χ²={res.chi2:.3e}"
        )
        assert res.status != "失败"

    def test_real_donghua_34_insitu_batch_and_export(self, tmp_path):
        samples = _samples_dir()
        dh_path = samples / "dh_EtOH_insitu_EIS.xlsx"
        if not dh_path.is_file():
            pytest.skip(f"缺少真实样本文件：{dh_path}")

        specs = load_spectra(dh_path, log=lambda *_: None)
        assert len(specs) == 34

        results = run_batch(specs, "auto", log=lambda *_: None)
        assert len(results) == 34

        print("\n[真实样本 东华 34 条原位 EIS 拟合结果]")
        n_fail = 0
        for sp, r in zip(specs, results):
            amap = r.aliases or (TEMPLATES[r.template_key].aliases if r.template_key in TEMPLATES else {})
            rev = {v: k for k, v in amap.items()}
            rs = r.params.get(rev.get("Rs", "R1"), float("nan"))
            rct = r.params.get(rev.get("Rct", "R2"), float("nan"))
            if r.status == "失败":
                n_fail += 1
            print(
                f"  #{sp.index:02d} {sp.group:9s} {sp.voltage:.4f}V | {r.template_key:9s} | "
                f"{r.status} | Rs={rs:.3f} Ω, Rct={rct:.3f} Ω | χ²={r.chi2:.2e}"
            )
        assert n_fail <= 2

        # 验证能完整导出 ZIP（仅对前 4 条抽样加速测试）
        out_zip = tmp_path / "dh_sample_EIS拟合.zip"
        export_results(specs[:4], results[:4], out_zip, origin=True, log=lambda *_: None)
        assert out_zip.is_file()
        assert "dh_sample_EIS拟合/origin/EIS_Fit_Origin.py" in _zip_dict(out_zip)


def test_settings_sheet_tracks_actual_fit_settings(tmp_path):
    """设置表按每条谱实际拟合设置写入：不同取值列序号范围，相同取值只写一个，旧结果才退回界面设置。"""
    from dataclasses import replace
    from ecsuite.core.eisfit.export import _build_settings_sheet

    freq = np.logspace(5, -1, 41)
    circ = parse_cdc("R(QR)")
    z = circ.impedance(freq, {"R1": 4.0, "CPE1-T": 2e-5, "CPE1-P": 0.85, "R2": 30.0})
    specs = [Spectrum(name=f"s{i}", freq=freq, z=z, index=i) for i in (1, 2, 3)]

    r1 = fit_spectrum(specs[0], "single_arc", weighting="modulus")
    r2 = fit_spectrum(specs[1], "single_arc", weighting="unit")
    r3 = fit_spectrum(specs[2], "single_arc", weighting="unit")
    assert r1.f_range is None and r1.exclude_inductive is True

    # 故意传入误导性的界面设置，导出“设置”表不应被它覆盖
    misleading = {
        "circuit_label": "WRONG",
        "weighting": "proportional",
        "f_range": (10.0, 100.0),
        "exclude_inductive": False,
    }
    out_zip = tmp_path / "mixed_w_EIS拟合.zip"
    export_results(specs, [r1, r2, r3], out_zip, settings=misleading, origin=False, log=lambda *_: None)
    files = _zip_dict(out_zip)
    df_set = pd.read_excel(io.BytesIO(files["mixed_w_EIS拟合/参数汇总.xlsx"]), sheet_name="设置")
    kv = dict(zip(df_set["项目"], df_set["值"]))
    assert kv["电路"] == "单弧 R(QR)"
    assert kv["权重"] == "模值加权（modulus）（第 1 条）；不加权（unit）（第 2–3 条）"
    assert kv["频率范围"] == "全部"
    assert kv["排除高频感抗点"] == "是（排除高频感抗点）"

    # 全部相同时只写一个值，不带序号
    r2_mod = fit_spectrum(specs[1], "single_arc", weighting="modulus")
    r3_mod = fit_spectrum(specs[2], "single_arc", weighting="modulus")
    df_same = _build_settings_sheet([r1, r2_mod, r3_mod], misleading)
    kv_same = dict(zip(df_same["项目"], df_same["值"]))
    assert kv_same["权重"] == "模值加权（modulus）"

    # 自定义电路只写 CDC
    r_custom = fit_spectrum(specs[0], "R(CR)", weighting="modulus")
    df_custom = _build_settings_sheet([r_custom], misleading)
    kv_custom = dict(zip(df_custom["项目"], df_custom["值"]))
    assert kv_custom["电路"] == "R(CR)"

    # 旧结果（f_range 与 exclude_inductive 均为 None）才退回用 settings
    r_old = replace(r1, f_range=None, exclude_inductive=None)
    df_old = _build_settings_sheet([r_old], misleading)
    kv_old = dict(zip(df_old["项目"], df_old["值"]))
    assert kv_old["频率范围"] == "10 Hz ~ 100 Hz"
    assert kv_old["排除高频感抗点"] == "否（保留全部点）"

    # 失败结果也记录实际使用的 f_range 与 exclude_inductive
    r_fail = fit_spectrum(specs[0], "single_arc", f_range=(1e9, 1e10), exclude_inductive=False)
    assert r_fail.status == "失败"
    assert r_fail.f_range == (1e9, 1e10)
    assert r_fail.exclude_inductive is False
