# -*- coding: utf-8 -*-
"""
等效电路拟合结果导出（无界面依赖，使用 matplotlib Agg，不依赖 Qt）。

按 Spec 第 5.2 / 5.3 节输出单个 ZIP（<来源名>_EIS拟合.zip）：
    <来源名>_EIS拟合/
    ├── 参数汇总.xlsx      工作表：参数 / 拟合曲线 / 设置
    ├── 参数汇总.txt       “参数”表的 Tab 分隔版本（UTF-8 带 BOM）
    ├── fits/<分组>/<序号>_<分组>_<电位>V_fit.txt
    ├── figures/<分组>/<序号>_<分组>_<电位>V_fit.png
    ├── trend/参数趋势.png （>= 2 条谱时）
    ├── check/数据核对.xlsx、KK_overview.png、DRT_peaks.png（做过 KK 检验或 DRT 对照时）
    └── origin/EIS_Fit_Origin.py、如何在Origin里生成图表.txt（origin=True 时）
"""
from __future__ import annotations

import datetime as _dt
import math
import os
import re
import tempfile
import zipfile
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any, Optional, Union

import matplotlib
import numpy as np
import pandas as pd
from matplotlib.backends.backend_agg import FigureCanvasAgg
from ..figio import AUX, savefig
from matplotlib.figure import Figure

from ... import __version__ as ECSUITE_VERSION
from .. import describe, origin_export
from .circuit import Spectrum, TEMPLATES
from .fit import FitResult

FIT_ORIGIN_SCRIPT_NAME = "EIS_Fit_Origin.py"

FIT_ORIGIN_README_TEXT = """用 Origin 打开 EIS 等效电路拟合结果（需要 Origin 2021 及以上，不需要另外安装任何东西）

1. 把压缩包解压，记下 EIS_Fit_Origin.py 的完整路径
2. 打开 Origin，新建一个空项目
3. 菜单 Window → Script Window，输入下面这一行后回车（路径换成你自己的）：

       run -pyf "D:\\你的文件夹\\origin\\EIS_Fit_Origin.py"

4. 等几秒钟，工作簿和图就建好了，自己另存为 .opju 即可

脚本只往当前项目里添加工作簿和图，不会新建、关闭或保存项目，也不会改动已有的内容。

会得到：
  工作簿 拟合参数    工作表 params（各条谱的参数、误差%、统计量与派生量）；
                     有电位且 >= 2 条谱时附带工作表 trend（主要电阻趋势数据）
  工作簿 拟合曲线    每条谱 5 列：f、Z'、-Z''、Z'_fit、-Z''_fit
  图 Nyquist_fit     实测散点 + 拟合线（viridis 按测量顺序着色）
  图 参数趋势        有电位且 >= 2 条谱时：主要电阻随电位变化（charge / discharge 分开）
"""

_ALIAS_ORDER = ("Rs", "Rsei", "R_HF", "R_MF", "Rct")
_WEIGHT_LABELS = {
    "modulus": "模值加权（modulus）",
    "proportional": "比例加权（proportional）",
    "unit": "不加权（unit）",
}
_SAFE_NAME_RE = re.compile(r'[\\/:*?"<>|\s]+')
# 中文字体：画完图后直接给每个文字对象指定（见 apply_cjk_font），不改全局 rcParams["font.sans-serif"]。
# 导出在后台线程里画图，界面同时也在画；临时改全局设置会互相覆盖，中文可能变成方框。
CJK_FAMILY = ["Microsoft YaHei", "SimHei", "DejaVu Sans"]
_PLOT_RC = {"axes.unicode_minus": False}


def apply_cjk_font(fig) -> None:
    """给图里已有的所有文字指定中文字体列表（线程安全，不影响其他模块的图）。"""
    from matplotlib.text import Text
    for t in fig.findobj(Text):
        t.set_fontfamily(CJK_FAMILY)
_GROUP_COLORS = {
    "initial": "#3C5488",
    "charge": "#E64B35",
    "discharge": "#00A087",
}
_FALLBACK_COLORS = ["#E64B35", "#4DBBD5", "#00A087", "#3C5488", "#F39B7F", "#8491B4"]
_PARAM_MARKERS = ["o", "s", "^", "D", "v", "P"]


def _sanitize_stem(name: str) -> str:
    cleaned = _SAFE_NAME_RE.sub("_", str(name).strip()).strip("._")
    return cleaned or "spectrum"


def _read_setting(settings: Optional[Any], key: str, default: Any = None) -> Any:
    if settings is None:
        return default
    if isinstance(settings, Mapping):
        return settings.get(key, default)
    return getattr(settings, key, default)


def _aliases_for_result(res: FitResult) -> dict[str, str]:
    """返回该拟合结果的 {参数名 -> 别名} 映射，例如 {'R1': 'Rs', 'R2': 'Rct'}。"""
    if res.aliases:
        return dict(res.aliases)
    if res.template_key and res.template_key in TEMPLATES:
        return dict(TEMPLATES[res.template_key].aliases)
    for tmpl in TEMPLATES.values():
        if tmpl.cdc and tmpl.cdc == res.circuit.normalized_cdc:
            return dict(tmpl.aliases)
    return {}


def _clean_float(v: Any) -> Optional[float]:
    try:
        fv = float(v)
    except (TypeError, ValueError):
        return None
    return fv if math.isfinite(fv) else None


def _clean_list(arr: np.ndarray) -> list[Optional[float]]:
    a = np.asarray(arr, dtype=float).ravel()
    return [float(v) if math.isfinite(v) else None for v in a]


def _build_file_specs(spectra: Sequence[Spectrum]) -> list[tuple[int, str, str]]:
    """
    为每条谱生成 (显示序号, 子目录名, 文件名主干不含 _fit 后缀)。
    有分组且有有限电位：(<分组>, <序号>_<分组>_<电位>V)
    否则：("", <序号>_<原文件名>)
    """
    indices = [s.index if s.index > 0 else i for i, s in enumerate(spectra, start=1)]
    width = max(3, len(str(max(indices, default=1))))
    used: dict[tuple[str, str], int] = {}
    out: list[tuple[int, str, str]] = []

    for idx, spec in zip(indices, spectra):
        has_group = bool(spec.group and str(spec.group).strip())
        has_v = math.isfinite(spec.voltage)
        if has_group and has_v:
            sub = _sanitize_stem(str(spec.group))
            stem = f"{idx:0{width}d}_{sub}_{spec.voltage:.4f}V"
        else:
            sub = ""
            stem = f"{idx:0{width}d}_{_sanitize_stem(spec.name)}"
        key = (sub, stem)
        cnt = used.get(key, 0)
        used[key] = cnt + 1
        if cnt > 0:
            stem = f"{stem}_{cnt}"
        out.append((idx, sub, stem))
    return out


def _build_param_table(
    spectra: Sequence[Spectrum],
    results: Sequence[FitResult],
    file_specs: list[tuple[int, str, str]],
) -> tuple[pd.DataFrame, list[dict[str, Any]], list[dict[str, Any]]]:
    """
    构造“参数”汇总 DataFrame 以及给 Origin 脚本使用的 (param_columns, param_rows)。
    """
    # 收集全部别名、原始参数及单位、派生量（保序去重）
    alias_set: set[str] = set()
    param_order: list[str] = []
    param_units: dict[str, str] = {}
    derived_order: list[str] = []

    for res in results:
        amap = _aliases_for_result(res)
        alias_set.update(amap.values())
        for pname, unit in zip(res.circuit.param_names, res.circuit.units):
            if pname not in param_units:
                param_order.append(pname)
                param_units[pname] = unit
        for dname in res.derived:
            if dname not in derived_order:
                derived_order.append(dname)

    alias_cols = [a for a in _ALIAS_ORDER if a in alias_set] + sorted(alias_set - set(_ALIAS_ORDER))

    # 列定义：同时驱动 Excel/TXT 表头与 Origin 工作表列定义
    col_defs: list[dict[str, Any]] = [
        {"key": "序号", "lname": "序号", "units": "", "kind": "num"},
        {"key": "分组", "lname": "分组", "units": "", "kind": "str"},
        {"key": "电位(V)", "lname": "电位", "units": "V", "kind": "num"},
        {"key": "文件", "lname": "文件", "units": "", "kind": "str"},
        {"key": "电路", "lname": "电路", "units": "", "kind": "str"},
        {"key": "状态", "lname": "状态", "units": "", "kind": "str"},
        {"key": "χ²", "lname": "χ²", "units": "", "kind": "num"},
        {"key": "WSS", "lname": "WSS", "units": "", "kind": "num"},
        {"key": "残差RMS%", "lname": "残差RMS", "units": "%", "kind": "num"},
    ]
    for a in alias_cols:
        col_defs.append({"key": a, "lname": a, "units": "Ω", "kind": "num"})
    # 按含义命名的派生量（C_eff_ct 等）跟在电阻别名后面；带编号的留在最后，只表示电路里的位置
    named = [f"{q}_{a[1:].lstrip('_')}" for a in alias_cols for q in ("C_eff", "f_c")]
    named = [n for n in named if n in derived_order]
    derived_order = [d for d in derived_order if d not in named]
    for dname in named:
        col_defs.append({"key": dname, "lname": dname, "units": "F" if dname.startswith("C_eff") else "Hz", "kind": "num"})
    for pname in param_order:
        col_defs.append({"key": pname, "lname": pname, "units": param_units[pname], "kind": "num"})
        col_defs.append({"key": f"{pname}_误差%", "lname": f"{pname}_误差%", "units": "%", "kind": "num"})
    for dname in derived_order:
        dunit = "F" if dname.startswith("C_eff") else ("Hz" if dname.startswith("f_c") else "")
        col_defs.append({"key": dname, "lname": dname, "units": dunit, "kind": "num"})
    col_defs.append({"key": "警告", "lname": "警告", "units": "", "kind": "str"})
    col_defs.append({"key": "提示", "lname": "提示", "units": "", "kind": "str"})

    df_rows: list[dict[str, Any]] = []
    origin_rows: list[dict[str, Any]] = []

    for (idx, _, _), spec, res in zip(file_specs, spectra, results):
        amap = _aliases_for_result(res)
        rev_alias = {alias: pname for pname, alias in amap.items()}
        row: dict[str, Any] = {
            "序号": idx,
            "分组": spec.group or "",
            "电位(V)": float(spec.voltage) if math.isfinite(spec.voltage) else np.nan,
            "文件": spec.name,
            "电路": res.circuit.normalized_cdc,
            "状态": res.status,
            "χ²": res.chi2 if math.isfinite(res.chi2) else np.nan,
            "WSS": res.wss if math.isfinite(res.wss) else np.nan,
            "残差RMS%": res.rms_pct if math.isfinite(res.rms_pct) else np.nan,
        }
        for a in alias_cols:
            pname = rev_alias.get(a)
            val = res.params.get(pname, np.nan) if pname else np.nan
            row[a] = val if (val is not None and math.isfinite(val)) else np.nan
        for pname in param_order:
            val = res.params.get(pname, np.nan)
            err = res.stderr_pct.get(pname, np.nan)
            row[pname] = val if (val is not None and math.isfinite(val)) else np.nan
            row[f"{pname}_误差%"] = err if (err is not None and math.isfinite(err)) else np.nan
        for dname in named + derived_order:
            dval = res.derived.get(dname, np.nan)
            row[dname] = dval if (dval is not None and math.isfinite(dval)) else np.nan
        row["警告"] = "；".join(res.warnings)
        row["提示"] = "；".join(res.notes)

        df_rows.append(row)
        orow: dict[str, Any] = {}
        for cdef in col_defs:
            k = cdef["key"]
            v = row[k]
            if cdef["kind"] == "str":
                orow[k] = "" if v is None else str(v)
            else:
                orow[k] = _clean_float(v)
        origin_rows.append(orow)

    df = pd.DataFrame(df_rows, columns=[c["key"] for c in col_defs])
    return df, col_defs, origin_rows


def _build_curves_sheet(
    spectra: Sequence[Spectrum],
    results: Sequence[FitResult],
    file_specs: list[tuple[int, str, str]],
) -> pd.DataFrame:
    """构造 Excel “拟合曲线”工作表（每条谱 5 列：f、Z'、-Z''、Z'_fit、-Z''_fit）。"""
    max_len = max((s.freq.size for s in spectra), default=0)
    cols: dict[str, np.ndarray] = {}

    def _pad(arr: np.ndarray) -> np.ndarray:
        a = np.asarray(arr, dtype=float).ravel()
        if a.size >= max_len:
            return a[:max_len]
        out = np.full(max_len, np.nan, dtype=float)
        out[: a.size] = a
        return out

    for (idx, _, _), spec, res in zip(file_specs, spectra, results):
        prefix = f"#{idx}_{spec.name}"
        cols[f"{prefix}_f(Hz)"] = _pad(spec.freq)
        cols[f"{prefix}_Z'(Ω)"] = _pad(spec.z.real)
        cols[f"{prefix}_-Z''(Ω)"] = _pad(-spec.z.imag)
        cols[f"{prefix}_Z'_fit(Ω)"] = _pad(res.z_fit.real)
        cols[f"{prefix}_-Z''_fit(Ω)"] = _pad(-res.z_fit.imag)

    return pd.DataFrame(cols)


def _format_weight_label(weighting: str) -> str:
    return _WEIGHT_LABELS.get(weighting, str(weighting))


def _format_circuit_label(res: FitResult, settings: Optional[Any]) -> str:
    if res.template_key and res.template_key in TEMPLATES:
        tmpl = TEMPLATES[res.template_key]
        if tmpl.cdc:
            return tmpl.label
    if res.circuit is not None:
        return res.circuit.normalized_cdc
    return str(_read_setting(settings, "circuit_label", "") or "")


def _format_frange_label(f_range: Optional[tuple[Optional[float], Optional[float]]]) -> str:
    if f_range is None or (f_range[0] is None and f_range[1] is None):
        return "全部"
    lo = "无下限" if f_range[0] is None else f"{f_range[0]:g} Hz"
    hi = "无上限" if f_range[1] is None else f"{f_range[1]:g} Hz"
    return f"{lo} ~ {hi}"


def _format_excl_label(excl: Optional[bool]) -> str:
    if excl is None:
        return "自动（无电感时排除 Z''>0，有电感时保留）"
    return "是（排除高频感抗点）" if excl else "否（保留全部点）"


def _format_index_ranges(indices: Sequence[int]) -> str:
    """把序号列表排序去重后合并成连续范围（例如 1–7、9、11–12）。"""
    nums = sorted(dict.fromkeys(int(i) for i in indices))
    if not nums:
        return ""
    parts: list[str] = []
    start = prev = nums[0]
    for n in nums[1:]:
        if n == prev + 1:
            prev = n
        else:
            parts.append(f"{start}" if start == prev else f"{start}–{prev}")
            start = prev = n
    parts.append(f"{start}" if start == prev else f"{start}–{prev}")
    return "、".join(parts)


def _format_setting_by_index(values: Sequence[str], indices: Sequence[int]) -> str:
    """取值全部相同时只写这一个值；不同时列出各取值及对应的谱序号范围。"""
    if not values:
        return ""
    groups: dict[str, list[int]] = {}
    for val, idx in zip(values, indices):
        groups.setdefault(val, []).append(idx)
    if len(groups) == 1:
        return next(iter(groups))
    return "；".join(f"{val}（第 {_format_index_ranges(idxs)} 条）" for val, idxs in groups.items())


def _build_settings_sheet(
    results: Sequence[FitResult],
    settings: Optional[Any],
    file_specs: Optional[list[tuple[int, str, str]]] = None,
) -> pd.DataFrame:
    """构造 Excel “设置”工作表（电路、权重、频率范围、排除感抗点按每条谱实际拟合设置写入）。"""
    if file_specs is not None and len(file_specs) == len(results):
        indices = [fs[0] for fs in file_specs]
    else:
        indices = list(range(1, len(results) + 1))

    fallback_weight = str(_read_setting(settings, "weighting", results[0].weighting if results else "modulus"))
    fallback_fr = _read_setting(settings, "f_range", None)
    fallback_excl = _read_setting(settings, "exclude_inductive", None)

    if results:
        circuit_vals = [_format_circuit_label(r, settings) for r in results]
        weight_vals = [_format_weight_label(r.weighting if r.weighting else fallback_weight) for r in results]
        # 新拟合结果总会写入 exclude_inductive；仅当 f_range 和 exclude_inductive 同时为 None 时视作旧结果退回用界面设置
        fr_vals = [
            _format_frange_label(
                fallback_fr if (r.f_range is None and r.exclude_inductive is None) else r.f_range
            )
            for r in results
        ]
        excl_vals = [
            _format_excl_label(fallback_excl if r.exclude_inductive is None else r.exclude_inductive)
            for r in results
        ]
        circuit_str = _format_setting_by_index(circuit_vals, indices)
        weighting_str = _format_setting_by_index(weight_vals, indices)
        f_range_str = _format_setting_by_index(fr_vals, indices)
        excl_str = _format_setting_by_index(excl_vals, indices)
    else:
        circuit_str = str(_read_setting(settings, "circuit_label", "") or "")
        weighting_str = _format_weight_label(fallback_weight)
        f_range_str = _format_frange_label(fallback_fr)
        excl_str = _format_excl_label(fallback_excl)

    zim_sign = _read_setting(settings, "zim_sign", "auto")
    n_ok = sum(1 for r in results if r.status == "成功")
    n_warn = sum(1 for r in results if r.status == "警告")
    n_fail = sum(1 for r in results if r.status == "失败")

    rows = [
        ("电路", circuit_str),
        ("权重", weighting_str),
        ("频率范围", f_range_str),
        ("排除高频感抗点", excl_str),
        ("虚部符号", zim_sign),
    ]
    if any(k.startswith("C_eff") for r in results for k in r.derived):
        rows.append(("有效电容公式", "Hsu–Mansfeld：C_eff = (T·R^(1−P))^(1/P)，R 为与 CPE 并联的电阻"))
    if any(k.startswith("f_c") for r in results for k in r.derived):
        rows.append(("列名说明", "Rsei、Rct、C_eff_sei、f_c_ct 等按含义命名，可以跨谱比较；"
                              "R2、CPE1-T、C_eff1、f_c1 等按电路里的位置编号，电路不同时同一列含义不同"))
    rows.extend([
        ("程序版本", f"ECSuite {ECSUITE_VERSION}"),
        ("导出时间", _dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")),
        ("谱图总数", len(results)),
        ("成功", n_ok),
        ("警告", n_warn),
        ("失败", n_fail),
    ])
    return pd.DataFrame(rows, columns=["项目", "值"])


def _write_single_fit_txt(path: Path, spec: Spectrum, res: FitResult) -> None:
    """写出单条谱的拟合数据文本（8 列，Tab 分隔，UTF-8 带 BOM）。"""
    df = pd.DataFrame({
        "f(Hz)": spec.freq,
        "Z'(Ω)": spec.z.real,
        "-Z''(Ω)": -spec.z.imag,
        "Z'_fit(Ω)": res.z_fit.real,
        "-Z''_fit(Ω)": -res.z_fit.imag,
        "残差实部(%)": res.residual_real_pct,
        "残差虚部(%)": res.residual_imag_pct,
        "是否参与拟合": ["是" if m else "否" for m in res.mask],
    })
    df.to_csv(path, sep="\t", index=False, encoding="utf-8-sig")


def _plot_single_fit_png(path: Path, spec: Spectrum, res: FitResult) -> None:
    """绘制单条谱图：Nyquist（含分界点）+ Bode（|Z|/相位）+ 残差图（纯 Agg）。"""
    with matplotlib.rc_context(_PLOT_RC):
        fig = Figure(figsize=(10.5, 5.2), dpi=150)
        FigureCanvasAgg(fig)
        gs = fig.add_gridspec(2, 2, width_ratios=[1.15, 1.0], wspace=0.34, hspace=0.36)

        ax_ny = fig.add_subplot(gs[:, 0])
        ax_bode = fig.add_subplot(gs[0, 1])
        ax_res = fig.add_subplot(gs[1, 1])

        mask = res.mask
        z_re = spec.z.real
        neg_im = -spec.z.imag

        # Nyquist
        if np.any(mask):
            ax_ny.scatter(
                z_re[mask], neg_im[mask], s=22, color="#1F77B4",
                label="实测（拟合）", zorder=3,
            )
        if np.any(~mask):
            ax_ny.scatter(
                z_re[~mask], neg_im[~mask], s=26, facecolors="none",
                edgecolors="#7F7F7F", linewidths=1.0, label="排除点", zorder=2,
            )
        if res.status != "失败" and np.all(np.isfinite(res.z_smooth)):
            ax_ny.plot(
                res.z_smooth.real, -res.z_smooth.imag, color="#E64B35",
                linewidth=1.8, label=f"拟合 ({res.circuit.normalized_cdc})", zorder=4,
            )
        if res.arc_split is not None and res.arc_split.splits:
            valid_sp = [idx for idx in res.arc_split.splits if 0 <= idx < z_re.size]
            if valid_sp:
                ax_ny.scatter(
                    z_re[valid_sp], neg_im[valid_sp], s=55, marker="D",
                    color="#F39B7F", edgecolors="#B22222", linewidths=1.0,
                    label="分界点", zorder=5, gid=AUX,
                )
                for idx in valid_sp:
                    ax_ny.axvline(z_re[idx], color="#888888", linestyle="--", linewidth=0.9, alpha=0.75, gid=AUX)

        ax_ny.set_xlabel("Z' / Ω")
        ax_ny.set_ylabel("-Z'' / Ω")
        ax_ny.set_aspect("equal", adjustable="datalim")
        ax_ny.grid(True, linestyle=":", alpha=0.4)
        ax_ny.legend(fontsize=8, loc="best", framealpha=0.85)
        title_v = f" ({spec.voltage:.4f} V)" if math.isfinite(spec.voltage) else ""
        ax_ny.set_title(f"{spec.name}{title_v} — {res.status}", fontsize=10, gid=AUX)

        # Bode: |Z| + 相位
        freq = spec.freq
        z_mod = np.abs(spec.z)
        phase = np.angle(spec.z, deg=True)
        ax_bode.loglog(freq[mask], z_mod[mask], "o", ms=3.2, color="#1F77B4", label="|Z| 实测")
        if np.any(~mask):
            ax_bode.loglog(freq[~mask], z_mod[~mask], "o", ms=3.5, mfc="none", mec="#7F7F7F")
        if res.status != "失败" and np.all(np.isfinite(res.z_smooth)):
            ax_bode.loglog(res.freq_smooth, np.abs(res.z_smooth), "-", lw=1.4, color="#E64B35", label="|Z| 拟合")
        ax_bode.set_ylabel("|Z| / Ω", color="#1F77B4")
        ax_bode.tick_params(axis="y", labelcolor="#1F77B4", labelsize=8)
        ax_bode.tick_params(axis="x", labelsize=8)
        ax_bode.grid(True, which="both", linestyle=":", alpha=0.35)

        ax_ph = ax_bode.twinx()
        ax_ph.semilogx(freq[mask], -phase[mask], "^", ms=3.0, color="#00A087", alpha=0.85, label="-Phase 实测")
        if res.status != "失败" and np.all(np.isfinite(res.z_smooth)):
            ax_ph.semilogx(res.freq_smooth, -np.angle(res.z_smooth, deg=True), "--", lw=1.2, color="#006D5B")
        ax_ph.set_ylabel("-Phase / °", color="#00A087")
        ax_ph.tick_params(axis="y", labelcolor="#00A087", labelsize=8)
        ax_bode.set_title("Bode 图", fontsize=9.5, gid=AUX)

        # 残差图
        ax_res.axhline(0.0, color="#444444", lw=0.8, ls="--")
        if res.status != "失败":
            ax_res.semilogx(
                freq[mask], res.residual_real_pct[mask], "o-", ms=2.8, lw=0.9,
                color="#3C5488", label="实部残差 %",
            )
            ax_res.semilogx(
                freq[mask], res.residual_imag_pct[mask], "s-", ms=2.8, lw=0.9,
                color="#E64B35", label="虚部残差 %",
            )
            ax_res.legend(fontsize=7.5, loc="best", framealpha=0.85)
        ax_res.set_xlabel("f / Hz")
        ax_res.set_ylabel("残差 / %")
        ax_res.tick_params(labelsize=8)
        ax_res.grid(True, which="both", linestyle=":", alpha=0.35)

        fig.subplots_adjust(left=0.08, right=0.92, top=0.91, bottom=0.11)
        apply_cjk_font(fig)
        savefig(fig, path, dpi=150)


def _extract_trend_data(
    spectra: Sequence[Spectrum],
    results: Sequence[FitResult],
    file_specs: list[tuple[int, str, str]],
) -> dict[str, Any]:
    """
    提取主要电阻随电位（有电位时按分组分开）或随序号变化的趋势序列，
    供 trend/参数趋势.png 和 origin_fit_script.py 共同使用。
    """
    valid_items = [
        (idx, spec, res)
        for (idx, _, _), spec, res in zip(file_specs, spectra, results)
        if res.status != "失败"
    ]
    if len(valid_items) < 2:
        return {"has_voltage": False, "series": []}

    has_voltage = sum(1 for _, s, _ in valid_items if math.isfinite(s.voltage)) >= 2

    # 确定要画的主要电阻名称：优先模板别名（Rs/Rsei/R_HF/R_MF/Rct），无别名时退回 R1/R2/R3...
    alias_names: set[str] = set()
    raw_r_names: list[str] = []
    for _, _, res in valid_items:
        amap = _aliases_for_result(res)
        alias_names.update(amap.values())
        for e in res.circuit.elements:
            if e.symbol == "R" and e.param_names[0] not in raw_r_names:
                raw_r_names.append(e.param_names[0])

    if alias_names:
        target_params = [a for a in _ALIAS_ORDER if a in alias_names] + sorted(alias_names - set(_ALIAS_ORDER))
        use_alias = True
    else:
        target_params = raw_r_names[:5]
        use_alias = False

    def _get_val(res: FitResult, name: str) -> Optional[float]:
        if use_alias:
            amap = _aliases_for_result(res)
            for pname, alias in amap.items():
                if alias == name:
                    return _clean_float(res.params.get(pname))
            return None
        return _clean_float(res.params.get(name))

    series: list[dict[str, Any]] = []
    if has_voltage:
        groups = list(dict.fromkeys((s.group or "") for _, s, _ in valid_items if math.isfinite(s.voltage)))
        for grp in groups:
            grp_items = [(idx, s, r) for idx, s, r in valid_items if (s.group or "") == grp and math.isfinite(s.voltage)]
            for pname in target_params:
                xs: list[float] = []
                ys: list[float] = []
                for _, s, r in grp_items:
                    val = _get_val(r, pname)
                    if val is not None:
                        xs.append(float(s.voltage))
                        ys.append(val)
                if xs:
                    lbl = f"{grp} {pname}" if grp else pname
                    series.append({"group": grp, "param": pname, "label": lbl, "x": xs, "y": ys})
    else:
        for pname in target_params:
            xs = []
            ys = []
            for idx, _, r in valid_items:
                val = _get_val(r, pname)
                if val is not None:
                    xs.append(float(idx))
                    ys.append(val)
            if xs:
                series.append({"group": "", "param": pname, "label": pname, "x": xs, "y": ys})

    return {"has_voltage": has_voltage, "series": series}


def _plot_trend_png(path: Path, trend: dict[str, Any]) -> None:
    """绘制主要电阻参数趋势图（trend/参数趋势.png）。"""
    series = trend.get("series", [])
    if not series:
        return

    has_voltage = bool(trend.get("has_voltage"))
    params_seen = list(dict.fromkeys(s["param"] for s in series))

    with matplotlib.rc_context(_PLOT_RC):
        fig = Figure(figsize=(8.2, 4.8), dpi=150)
        FigureCanvasAgg(fig)
        ax = fig.add_subplot(111)

        for i, ser in enumerate(series):
            grp = ser.get("group", "")
            p_idx = params_seen.index(ser["param"])
            marker = _PARAM_MARKERS[p_idx % len(_PARAM_MARKERS)]
            if has_voltage and grp:
                color = _GROUP_COLORS.get(grp, _FALLBACK_COLORS[i % len(_FALLBACK_COLORS)])
                ls = "-" if p_idx == 0 else ("--" if p_idx == 1 else ":")
            else:
                color = _FALLBACK_COLORS[p_idx % len(_FALLBACK_COLORS)]
                ls = "-"
            ax.plot(
                ser["x"], ser["y"], marker=marker, linestyle=ls, linewidth=1.6,
                markersize=5.0, color=color, label=ser["label"],
            )

        ax.set_xlabel("电位 E / V" if has_voltage else "测量序号")
        ax.set_ylabel("电阻 / Ω")
        ax.set_title("主要电阻拟合参数趋势")
        ax.grid(True, linestyle=":", alpha=0.45)
        ax.legend(fontsize=8.5, loc="best", ncol=2 if len(series) > 4 else 1, framealpha=0.88)
        apply_cjk_font(fig)          # 要在排版前指定字体，否则排版按默认字体测量中文会报缺字
        fig.tight_layout()
        savefig(fig, path, dpi=150)


def pack_origin_fit_data(
    spectra: Sequence[Spectrum],
    results: Sequence[FitResult],
    param_columns: list[dict[str, Any]],
    param_rows: list[dict[str, Any]],
    file_specs: list[tuple[int, str, str]],
    trend: dict[str, Any],
) -> dict[str, Any]:
    """整理供 origin_fit_script.py 使用的纯 JSON 字典。"""
    spec_items: list[dict[str, Any]] = []
    for (idx, _, _), spec, res in zip(file_specs, spectra, results):
        spec_items.append({
            "index": int(idx),
            "group": spec.group or "",
            "voltage": _clean_float(spec.voltage),
            "name": spec.name,
            "cdc": res.circuit.normalized_cdc,
            "status": res.status,
            "freq": _clean_list(spec.freq),
            "z_re": _clean_list(spec.z.real),
            "neg_z_im": _clean_list(-spec.z.imag),
            "z_re_fit": _clean_list(res.z_fit.real),
            "neg_z_im_fit": _clean_list(-res.z_fit.imag),
        })
    return {
        "param_columns": param_columns,
        "param_rows": param_rows,
        "spectra": spec_items,
        "trend": trend,
    }


def export_results(
    spectra: Sequence[Spectrum],
    results: Sequence[FitResult],
    out_zip: Union[str, Path],
    settings: Optional[Any] = None,
    origin: bool = True,
    log=print,
    source_name: Optional[str] = None,
    check: Optional[Mapping[str, Any]] = None,
) -> Path:
    """
    将等效电路拟合结果打包导出为单个 ZIP（Spec 5.2 & 5.3）。

    参数：
    - spectra：Spectrum 序列
    - results：对应的 FitResult 序列（长度可 <= spectra，例如中途停止时仅导出已完成部分）
    - out_zip：目标 ZIP 文件路径
    - settings：拟合设置（FitSettings 或 dict）
    - origin：是否同时输出 origin/EIS_Fit_Origin.py 与说明（默认 True）
    - log：日志回调
    - source_name：可选来源名，决定 ZIP 内顶层目录 `<来源名>_EIS拟合`
    - check：可选，KK 检验和 DRT 对照的结果，dict(spectra=, kk=, cmp=)，多写一个 check/ 文件夹。
      其中的 spectra 可以是全部谱（没拟合的也算），kk、cmp 按它里面的位置对应
    """
    n_pairs = min(len(spectra), len(results))
    if n_pairs == 0:
        raise ValueError("没有可导出的拟合结果。")
    spectra_used = list(spectra[:n_pairs])
    results_used = list(results[:n_pairs])

    out_path = Path(out_zip)
    out_path.parent.mkdir(parents=True, exist_ok=True)

    # 确定 ZIP 内顶层文件夹名：<来源名>_EIS拟合
    src = source_name or _read_setting(settings, "source_name", None) or _read_setting(settings, "source", None)
    if src:
        base_name = _sanitize_stem(str(src))
        root_folder = base_name if base_name.endswith("_EIS拟合") else f"{base_name}_EIS拟合"
    else:
        stem = out_path.stem
        root_folder = stem if stem.endswith("_EIS拟合") else f"{stem}_EIS拟合"

    file_specs = _build_file_specs(spectra_used)
    param_df, param_cols, param_rows = _build_param_table(spectra_used, results_used, file_specs)
    curves_df = _build_curves_sheet(spectra_used, results_used, file_specs)
    settings_df = _build_settings_sheet(results_used, settings, file_specs=file_specs)
    trend = _extract_trend_data(spectra_used, results_used, file_specs)

    with tempfile.TemporaryDirectory(prefix="ecsuite_eisfit_") as tmp_dir:
        work = Path(tmp_dir)
        fits_dir = work / "fits"
        figs_dir = work / "figures"
        fits_dir.mkdir(parents=True, exist_ok=True)
        figs_dir.mkdir(parents=True, exist_ok=True)

        # 1. 参数汇总.xlsx（三个工作表：参数 / 拟合曲线 / 设置）
        xlsx_path = work / "参数汇总.xlsx"
        with pd.ExcelWriter(xlsx_path, engine="openpyxl") as writer:
            param_df.to_excel(writer, sheet_name="参数", index=False)
            curves_df.to_excel(writer, sheet_name="拟合曲线", index=False)
            settings_df.to_excel(writer, sheet_name="设置", index=False)

        # 2. 参数汇总.txt（UTF-8 带 BOM，Tab 分隔）
        param_df.to_csv(work / "参数汇总.txt", sep="\t", index=False, encoding="utf-8-sig")

        # 3. 单条谱拟合数据与图
        for (_, sub, stem), spec, res in zip(file_specs, spectra_used, results_used):
            fit_parent = fits_dir / sub if sub else fits_dir
            fig_parent = figs_dir / sub if sub else figs_dir
            fit_parent.mkdir(parents=True, exist_ok=True)
            fig_parent.mkdir(parents=True, exist_ok=True)
            _write_single_fit_txt(fit_parent / f"{stem}_fit.txt", spec, res)
            _plot_single_fit_png(fig_parent / f"{stem}_fit.png", spec, res)

        # 4. 参数趋势图（>= 2 条谱且有有效数据时）
        if len(spectra_used) >= 2 and trend.get("series"):
            trend_dir = work / "trend"
            trend_dir.mkdir(parents=True, exist_ok=True)
            _plot_trend_png(trend_dir / "参数趋势.png", trend)

        # 5. Origin 脚本包
        if origin:
            origin_data = pack_origin_fit_data(
                spectra_used, results_used, param_cols, param_rows, file_specs, trend
            )
            origin_export.write_origin_package(
                str(work),
                origin_data,
                template="origin_fit_script.py",
                script_name=FIT_ORIGIN_SCRIPT_NAME,
                readme_text=FIT_ORIGIN_README_TEXT,
            )
            log("已输出 Origin 脚本：origin/EIS_Fit_Origin.py")

        # 6. KK 检验、和 DRT 对照（做过才有）
        if check:
            from ..eis_crosscheck import write_check
            if write_check(work / "check", **check):
                log("已输出核对结果：check/数据核对.xlsx")

        describe.attach(work, log, describe.eis_fit, spectra_used, results_used,
                        kk=(check or {}).get("kk"), drt_cmp=(check or {}).get("cmp"))

        # 7. 打包为 ZIP
        with zipfile.ZipFile(out_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            for dirpath, _, filenames in os.walk(work):
                for fname in sorted(filenames):
                    full = Path(dirpath) / fname
                    rel = full.relative_to(work).as_posix()
                    zf.write(full, f"{root_folder}/{rel}")

    log(f"拟合结果已导出：{out_path}（共 {n_pairs} 条谱）")
    return out_path
