# -*- coding: utf-8 -*-
"""
充放电分析结果导出（不依赖界面）：一个 ZIP，

    <名称>_充放电分析/
    ├── 循环汇总.xlsx     总览 + 每个文件的逐圈汇总
    ├── 倍率.xlsx         每个文件的倍率段 + 对比表
    ├── 充放电曲线.xlsx   所选圈的曲线
    ├── dQdV.xlsx         所选圈的 dQ/dV、峰位随圈数、热图矩阵
    ├── GITT.xlsx         有 GITT 数据时
    ├── txt/              上面每个工作表一个 Tab 分隔的 .txt（UTF-8 带 BOM）
    ├── 图/               PNG
    ├── 设置.txt
    └── origin/Cycler_Origin.py、如何在Origin里生成图表.txt
"""
from __future__ import annotations

import datetime as _dt
import math
import os
import re
import tempfile
import zipfile
from dataclasses import replace
from pathlib import Path

import matplotlib
import numpy as np
import pandas as pd
from matplotlib.backends.backend_agg import FigureCanvasAgg
from matplotlib.figure import Figure

from ... import __version__ as ECSUITE_VERSION
from .. import describe, origin_export
from ..eisfit.export import apply_cjk_font
from ..figio import savefig
from . import plots
from .analysis import CE_MODE_LABELS, COLUMNS, capacity_for_plot
from .project import AnalysisOptions, CellResult

ORIGIN_SCRIPT_NAME = "Cycler_Origin.py"
ORIGIN_README_TEXT = """用 Origin 打开充放电分析结果（需要 Origin 2021 及以上，不需要另外安装任何东西）

1. 把压缩包解压，记下 Cycler_Origin.py 的完整路径
2. 打开 Origin，新建一个空项目
3. 菜单 Window → Script Window，输入下面这一行后回车（路径换成你自己的）：

       run -pyf "D:\\你的文件夹\\origin\\Cycler_Origin.py"

4. 等几秒到几十秒，工作簿和图就建好了，自己另存为 .opju 即可

脚本只往当前项目里添加工作簿和图，不会新建、关闭或保存项目，也不会改动已有的内容。

会得到：
  工作簿 循环汇总     每个文件一个工作表：圈数、充放电（比）容量、库仑效率、保持率、倍率
  图 循环性能         左轴容量（实心 = 放电，空心 = 充电），右轴库仑效率
  图 倍率性能         有倍率测试时：可逆容量 – 圈数，标出各段倍率
  工作簿 充放电曲线 / dQdV   所选圈的数据；每个文件一张曲线图、一张 dQ/dV 图
  工作簿 峰位、图 峰位_*     dQ/dV 峰位随圈数变化
  图 热图_*                   dQ/dV 热图（横轴电压，纵轴圈数）；工作簿 热图_* 是画图用的数据
  工作簿 GITT、图 GITT_*     有 GITT 数据时：log D – 电压
"""

_SAFE = re.compile(r'[\\/:*?"<>|\[\]\s]+')


def _safe(name: str, n: int = 40) -> str:
    s = _SAFE.sub("_", str(name).strip()).strip("._")
    return (s or "数据")[:n]


def _sheet(i: int, name: str, suffix: str = "") -> str:
    """Excel 工作表名：≤31 字符，不含 []:*?/\\。"""
    tail = f"_{suffix}" if suffix else ""
    room = 31 - len(f"{i}_") - len(tail)
    return f"{i}_{_safe(name, max(room, 1))}{tail}"


def _clean(a) -> list:
    out = []
    for v in np.asarray(a, dtype=float).ravel():
        out.append(float(v) if math.isfinite(v) else None)
    return out


def _wide(cols: list[tuple[str, np.ndarray]]) -> pd.DataFrame:
    """不同长度的列拼成一张表（短的补空）。"""
    n = max((len(v) for _, v in cols), default=0)
    data = {}
    for name, v in cols:
        v = np.asarray(v, dtype=float)
        pad = np.full(n, np.nan)
        pad[:len(v)] = v
        key, k = name, 2
        while key in data:
            key = f"{name} ({k})"; k += 1
        data[key] = pad
    return pd.DataFrame(data)


# ------------------------------------------------------------------ 表
def summary_table(r: CellResult) -> pd.DataFrame:
    df = r.summary.copy()
    rev_kind = "充电" if df.attrs.get("rev_kind") == "charge" else "放电"
    cols = dict(COLUMNS)
    cols["rev"] = f"可逆容量 ({df.attrs.get('rev_unit')}，取{rev_kind})"
    df["complete"] = np.where(df["complete"], "是", "否")
    if len(df) and df.attrs.get("tail_partial"):
        df.loc[df.index[-1], "complete"] = "否（未跑完）"
    keep = [c for c in COLUMNS if not (c in ("chg_mAh_g", "dchg_mAh_g") and not r.mass)
            and not (c in ("chg_mAh_cm2", "dchg_mAh_cm2") and not r.settings.area_cm2)]
    return df[keep].rename(columns=cols)


def overview_table(results: list[CellResult]) -> pd.DataFrame:
    rows = []
    for i, r in enumerate(results, 1):
        row = {"编号": i}
        row.update(r.overview)
        row["倍率识别"] = r.rate.note
        rows.append(row)
    return pd.DataFrame(rows)


RATE_CAP_COLUMNS = ("平均可逆容量", "标准差", "最后一圈容量")


def rate_table(r: CellResult) -> pd.DataFrame:
    """倍率段表，容量几列的表头带单位（界面和导出共用）。"""
    return r.rate.segments.rename(columns={c: f"{c} ({r.cap_unit})" for c in RATE_CAP_COLUMNS})


def dqdv_unit_text(r: CellResult) -> str:
    return "mAh/g/V" if r.mass else "mAh/V"


def rate_compare_table(results: list[CellResult]) -> pd.DataFrame | None:
    rr = [r for r in results if r.rate.is_rate_test]
    if not rr:
        return None
    labels = list(dict.fromkeys(l for r in rr for l in r.rate.segments["倍率"]))
    data = {"倍率": labels}
    for r in rr:
        seg = r.rate.segments
        first = seg.drop_duplicates("倍率").set_index("倍率")["平均可逆容量"]
        data[f"{r.name} ({r.cap_unit})"] = [first.get(l, np.nan) for l in labels]
    return pd.DataFrame(data)


def curves_table(r: CellResult) -> pd.DataFrame:
    cols = []
    for c in r.curves:
        lab = f"第{c.cycle}圈{plots.KIND_LABELS[c.kind]}"
        cols.append((f"{lab} 容量 ({r.cap_unit})", c.x))
        cols.append((f"{lab} 电压 (V)", c.y))
    return _wide(cols)


def dqdv_table(r: CellResult) -> pd.DataFrame:
    unit = dqdv_unit_text(r)
    cols = []
    for c in r.dqdv:
        lab = f"第{c.cycle}圈{plots.KIND_LABELS[c.kind]}"
        cols.append((f"{lab} 电压 (V)", c.v))
        cols.append((f"{lab} dQ/dV ({unit})", c.d))
    return _wide(cols)


def peaks_table(r: CellResult) -> pd.DataFrame:
    tr = r.peaks
    data = {"圈数": tr.cycles}
    for j, w in enumerate(tr.windows):
        data[f"{w.name} 峰位 (V)"] = tr.pos[:, j]
        data[f"{w.name} 峰高 ({dqdv_unit_text(r)})"] = tr.height[:, j]
    return pd.DataFrame(data)


def peak_windows_table(r: CellResult) -> pd.DataFrame:
    return pd.DataFrame([{"峰": w.name, "方向": plots.KIND_LABELS[w.kind], "窗口下限 (V)": w.lo,
                          "窗口上限 (V)": w.hi, f"参考圈峰位 (V)": w.ref_v,
                          f"参考圈峰高 ({dqdv_unit_text(r)})": w.ref_h}
                         for w in r.peak_windows])


def heatmap_table(h, unit: str = "") -> pd.DataFrame:
    """热图矩阵：一行一圈、一列一个电压，数值是 |dQ/dV|（单位写在左上角的表头里）。"""
    df = pd.DataFrame(h.z, columns=[f"{v:.4f}" for v in h.v])
    corner = "圈数 \\ 电压 (V)" + (f"；数值 |dQ/dV| ({unit})" if unit else "")
    df.insert(0, corner, h.cycles)
    return df


def settings_lines(results: list[CellResult], opts: AnalysisOptions) -> list[str]:
    g = opts.gitt
    lines = [f"ECSuite {ECSUITE_VERSION} 充放电分析", f"导出时间：{_dt.datetime.now():%Y-%m-%d %H:%M:%S}", ""]
    for i, r in enumerate(results, 1):
        c, s = r.cell, r.settings
        lines += [
            f"[{i}] {r.name}",
            f"  文件：{c.path}",
            f"  仪器：{c.info.get('仪器', c.source)}；" + "；".join(f"{k}：{v}" for k, v in c.info.items() if k != "仪器"),
            f"  活性物质质量：{s.mass_g * 1000:.5g} mg（{'文件' if s.mass_g == c.mass_g and c.mass_source == 'file' else '手动'}）"
            if s.mass_g else "  活性物质质量：未填写（只算容量）",
            f"  电极面积：{s.area_cm2:g} cm²" if s.area_cm2 else "  电极面积：未填写",
            f"  标称比容量：{s.nominal_mAh_g:g} mAh/g" if s.nominal_mAh_g else "  标称比容量：未知",
            f"  库仑效率方向：{CE_MODE_LABELS.get(s.ce_mode, s.ce_mode)}（实际：{'先放电' if r.summary.attrs.get('lead') == 'discharge' else '先充电'}）",
            f"  保持率参考圈：{r.summary.attrs.get('retention_ref')}",
            f"  倍率识别：{r.rate.note}",
        ]
        for note in r.summary.attrs.get("notes", []):
            lines.append(f"  说明：{note}")
        if s.rate_label_map:
            stale = set(r.summary.attrs.get("rate_renames_stale", []))
            live = [f"{a} → {b}" for a, b in s.rate_label_map.items() if a not in stale]
            if live:
                lines.append("  倍率标签修改：" + "；".join(live))
        lines.append(f"  dQ/dV 峰窗口：{'手动' if s.peak_windows else '自动'}（参考圈 {r.peak_ref}）")
        if r.gitt is not None:
            lines.append(f"  GITT：{r.gitt_note}")
        for w in c.warnings:
            lines.append(f"  提示：{w}")
        lines.append("")
    d, p = opts.dqdv, opts.peaks
    lines += [
        "[分析参数]",
        f"  曲线 / dQ/dV 圈号：{opts.cycles_text}",
        f"  热图 / 峰位圈号：{opts.heat_cycles_text or '全部完整圈'}；色标去掉两端 {opts.heat_clip:g}%",
        f"  dQ/dV：电压间隔 {d.dv_mV:g} mV，Savitzky–Golay 窗口 {d.smooth_window} 点 / {d.smooth_order} 阶，"
        f"放电支{'取负' if d.negate_discharge else '取正'}",
        f"  找峰：参考圈 {p.ref_cycle}，突出度 ≥ {p.prominence * 100:g}% 最大值，峰间距 ≥ {p.min_sep_mV:g} mV，"
        f"窗口半宽 ≤ {p.half_width_mV:g} mV，峰高 < 参考 {p.min_rel_height * 100:g}% 记为空",
        f"  GITT：脉冲 ≤ {g.max_pulse_h:g} h；ΔEt 取法 {'E–√t 拟合（' + f'{g.fit_lo:g}–{g.fit_hi:g} τ）' if g.dEt_method == 'sqrt' else '脉冲首末点'}；"
        f"L 给法 {dict(electrode='电极 m/(ρS)', particle='颗粒 r/3', direct='直接输入').get(g.length_mode, g.length_mode)}；"
        f"ρ={g.density_g_cm3}，M={g.molar_mass_g_mol}，V_M={g.molar_volume_cm3_mol}，r={g.radius_um} µm，L={g.length_cm} cm",
        "  D = 4/(πτ) · L² · (ΔEs/ΔEt)²（Weppner–Huggins）",
    ]
    return lines


# ------------------------------------------------------------------ 图
def _png(path: Path, draw, size=(7.2, 4.8)):
    fig = Figure(figsize=size, dpi=150)
    FigureCanvasAgg(fig)
    with matplotlib.rc_context({"axes.unicode_minus": False}):
        draw(fig)
        apply_cjk_font(fig)
        savefig(fig, path, dpi=150, facecolor=fig.get_facecolor())


# ------------------------------------------------------------------ Origin 数据
def pack_origin_data(results: list[CellResult]) -> dict:
    files = []
    colors = plots.file_colors(results)
    for i, r in enumerate(results, 1):
        df = r.summary
        spec = bool(r.mass)
        item = {
            "index": i, "name": r.name, "unit": r.cap_unit, "color": colors[i - 1],
            "cycle": _clean(df["cycle"]),
            "chg": _clean(capacity_for_plot(df, "chg", spec)),         # 最后一圈没跑完的半圈不画
            "dchg": _clean(capacity_for_plot(df, "dchg", spec)),
            "rev": _clean(df["rev"]), "ce": _clean(df["ce"]), "retention": _clean(df["retention"]),
            "rate": [str(x) for x in df["rate"]],
            "is_rate": bool(r.rate.is_rate_test),
            "segments": [{"label": s["倍率"], "start": int(s["起始圈"]), "end": int(s["结束圈"])}
                         for _, s in r.rate.segments.iterrows()],
            "curves": [{"label": f"第{c.cycle}圈{plots.KIND_LABELS[c.kind]}", "cycle": c.cycle, "kind": c.kind,
                        "x": _clean(c.x), "y": _clean(c.y)} for c in r.curves],
            "dqdv": [{"label": f"第{c.cycle}圈{plots.KIND_LABELS[c.kind]}", "cycle": c.cycle, "kind": c.kind,
                      "v": _clean(c.v), "d": _clean(c.d)} for c in r.dqdv],
            "peaks": {"cycles": list(map(int, r.peaks.cycles)),
                      "names": [w.name for w in r.peak_windows],
                      "kinds": [w.kind for w in r.peak_windows],
                      "pos": [_clean(r.peaks.pos[:, j]) for j in range(len(r.peak_windows))]},
            "heat": {},
            "gitt": None,
        }
        for k, h in r.heatmaps.items():
            if h is not None and len(h.cycles) >= 2:
                item["heat"][k] = {"cycles": list(map(int, h.cycles)), "v": _clean(h.v),
                                   "z": [_clean(row) for row in h.z], "vmin": h.vmin, "vmax": h.vmax}
        if r.gitt is not None and len(r.gitt):
            g = r.gitt
            item["gitt"] = {"kind": [str(x) for x in g["方向"]], "es": _clean(g["Es (V)"]),
                            "cap": _clean(g["比容量 (mAh/g)"]), "logd": _clean(g["log10 D"]),
                            "r": _clean(g["欧姆内阻 (Ω)"])}
        files.append(item)
    return {"files": files}


# ------------------------------------------------------------------ 主函数
def export_cycler(results: list[CellResult], out_zip, opts: AnalysisOptions, *, origin: bool = True,
                  log=print, title: str | None = None) -> Path:
    if not results:
        raise ValueError("没有可导出的数据。")
    # 先把颜色定下来：单个文件的图、只含部分文件的倍率图和对比图用同一种颜色
    results = [replace(r, settings=r.settings.copy(color=c)) for r, c in zip(results, plots.file_colors(results))]
    out = Path(out_zip)
    out.parent.mkdir(parents=True, exist_ok=True)
    root = f"{_safe(title or out.stem)}"
    if not root.endswith("充放电分析"):
        root += "_充放电分析"

    with tempfile.TemporaryDirectory(prefix="ecsuite_cycler_") as tmp:
        work = Path(tmp)
        (work / "txt").mkdir()
        (work / "图").mkdir()
        books: dict[str, list[tuple[str, pd.DataFrame]]] = {}

        ov = overview_table(results)
        books["循环汇总"] = [("总览", ov)] + [(_sheet(i, r.name), summary_table(r)) for i, r in enumerate(results, 1)]

        rate_sheets = [(_sheet(i, r.name), rate_table(r)) for i, r in enumerate(results, 1) if len(r.rate.segments)]
        cmp = rate_compare_table(results)
        if cmp is not None:
            rate_sheets.insert(0, ("对比", cmp))
        if rate_sheets:
            books["倍率"] = rate_sheets

        books["充放电曲线"] = [(_sheet(i, r.name), curves_table(r)) for i, r in enumerate(results, 1) if r.curves]
        dq = []
        for i, r in enumerate(results, 1):
            if r.dqdv:
                dq.append((_sheet(i, r.name, "dQdV"), dqdv_table(r)))
            if r.peak_windows:
                dq.append((_sheet(i, r.name, "峰窗口"), peak_windows_table(r)))
                dq.append((_sheet(i, r.name, "峰位"), peaks_table(r)))
            for k, h in r.heatmaps.items():
                if h is not None:
                    dq.append((_sheet(i, r.name, "热图" + plots.KIND_LABELS[k]),
                               heatmap_table(h, dqdv_unit_text(r))))
        books["dQdV"] = dq
        gitt = [(_sheet(i, r.name), r.gitt) for i, r in enumerate(results, 1) if r.gitt is not None and len(r.gitt)]
        if gitt:
            books["GITT"] = gitt

        for book, sheets in books.items():
            if not sheets:
                continue
            with pd.ExcelWriter(work / f"{book}.xlsx", engine="openpyxl") as xw:
                for name, df in sheets:
                    df.to_excel(xw, sheet_name=name, index=False)
            for name, df in sheets:
                df.to_csv(work / "txt" / f"{book}_{name}.txt", sep="\t", index=False, encoding="utf-8-sig")
            log(f"已写出 {book}.xlsx（{len(sheets)} 个工作表）")

        figdir = work / "图"
        _png(figdir / "循环性能.png", lambda f: plots.draw_cycling(f, results))
        if any(r.rate.is_rate_test for r in results):
            _png(figdir / "倍率性能.png", lambda f: plots.draw_rate(f, [r for r in results if r.rate.is_rate_test]))
        if len(results) > 1:
            _png(figdir / "充放电曲线_对比.png", lambda f: plots.draw_curves(f, results))
        for i, r in enumerate(results, 1):
            stem = f"{i}_{_safe(r.name, 30)}"
            if r.curves:
                _png(figdir / f"{stem}_充放电曲线.png", lambda f, r=r: plots.draw_curves(f, [r]))
            if r.dqdv:
                _png(figdir / f"{stem}_dQdV.png", lambda f, r=r: plots.draw_dqdv(f, [r]))
            if r.peak_windows and len(r.peaks.cycles):
                _png(figdir / f"{stem}_峰位.png", lambda f, r=r: plots.draw_peaks(f, r), size=(9, 4.2))
            if any(h is not None for h in r.heatmaps.values()):
                _png(figdir / f"{stem}_dQdV热图.png", lambda f, r=r: plots.draw_heatmap(f, r), size=(10, 4.4))
            if r.gitt is not None and len(r.gitt):
                _png(figdir / f"{stem}_GITT.png", lambda f, r=r: plots.draw_gitt(f, [r]), size=(12, 4))
        log("已画出 PNG 图")

        with open(work / "设置.txt", "w", encoding="utf-8-sig", newline="\r\n") as fh:
            fh.write("\n".join(settings_lines(results, opts)) + "\n")

        describe.attach(work, log, describe.cycler, results, opts)

        if origin:
            origin_export.write_origin_package(str(work), pack_origin_data(results),
                                               template="cycler_origin_script.py",
                                               script_name=ORIGIN_SCRIPT_NAME, readme_text=ORIGIN_README_TEXT)
            log(f"已输出 Origin 脚本：origin/{ORIGIN_SCRIPT_NAME}")

        with zipfile.ZipFile(out, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            for dirpath, _, files in os.walk(work):
                for fn in sorted(files):
                    full = Path(dirpath) / fn
                    zf.write(full, f"{root}/{full.relative_to(work).as_posix()}")
    log(f"已导出：{out}（{len(results)} 个文件）")
    return out
