# -*- coding: utf-8 -*-
"""
DRT 批量处理核心（无界面依赖）。

流程：输入文件夹 → 逐个文件做 pyDRTtools "Simple Run" → 结果写入临时目录
      → 打包成一个 zip。不再依赖项目里的 data / data_out / figures 三个文件夹。

zip 内结构：
    <输入文件夹名>_DRT/
        data_out/xxx_DRT.txt        两列：tau_s  gamma（制表符分隔，无表头）
        figures/xxx_DRT.png
        figures/xxx_Nyquist.png
        parameters.txt              本次使用的参数、每个文件的 lambda、失败记录
        data/...                    （可选）原始数据副本
        summary/...                 （可选）原位汇总：DRT_all.xlsx、叠加图、DRT_map.png
        origin/DRT_Origin.py        （可选）Origin 脚本：在 Origin 里运行，得到数据表和画好的图

相对原 DRT_Batch 的扩展（平铺文件夹的默认行为不变）：
    recursive=True       连同子文件夹一起处理，结果保持子文件夹结构
    subdirs=[...]        只处理指定的一级子文件夹（如 charge / discharge）
    insitu_summary=True  生成原位汇总表和叠加图 / 二维图（EIS 分段联动时使用）
"""
import json
import os
import re
import shutil
import tempfile
import time
import traceback
import warnings
import zipfile
from dataclasses import asdict

import numpy as np
import pandas as pd

# 只用面向对象的 Figure + Agg 画布出图，不依赖 pyplot 的全局状态，
# 这样在后台线程里画图是安全的，也不受 pyDRTtools.GUI 里 mpl.use("Qt5Agg") 的影响。
from matplotlib.figure import Figure
from matplotlib.backends.backend_agg import FigureCanvasAgg

from pyDRTtools.runs import EIS_object, simple_run, basics

try:  # 关掉 cvxopt 每次迭代的打印，省时间
    from cvxopt import solvers as _cvx_solvers
    _cvx_solvers.options["show_progress"] = False
except Exception:  # pragma: no cover
    pass


from .drt_options import (DISCRETIZATIONS, DATA_USED, INDUCTANCE, DERIVATIVES,
                          LAMBDA_METHODS, RBF_SHAPES, DRTParams)

from .drt_files import MANIFEST_NAME, list_input_files, default_zip_path


# ---------------------------------------------------------------- 读数据
def load_eis(path):
    """读三列数据：f_Hz, Z', Z''。兼容制表符/空格/逗号分隔，以及一行表头。"""
    ext = os.path.splitext(path)[1].lower()
    data = None
    if ext == ".csv":
        attempts = [lambda: pd.read_csv(path, header=None).to_numpy(dtype=float),
                    lambda: pd.read_csv(path, header=0).to_numpy(dtype=float)]
    else:
        attempts = [lambda: np.loadtxt(path),
                    lambda: np.loadtxt(path, delimiter=","),
                    lambda: np.loadtxt(path, skiprows=1),
                    lambda: np.loadtxt(path, delimiter=",", skiprows=1)]
    last_err = None
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        for fn in attempts:
            try:
                d = np.atleast_2d(fn())
            except Exception as e:
                last_err = e
                continue
            if d.size and d.shape[1] >= 3 and np.isfinite(d[:, :3]).all():
                data = d
                break
            last_err = ValueError(f"读到 {d.shape[1] if d.size else 0} 列有效数字")
    if data is None:
        raise ValueError(f"无法读成三列数值数据（f, Z', Z''）：{last_err}")
    return EIS_object(data[:, 0], data[:, 1], data[:, 2])


# ---------------------------------------------------------------- 计算
def run_one_file(path, p: DRTParams):
    """与原 run_DRT.py / pyDRTtools GUI 的 Simple Run 逻辑一致。"""
    entry = load_eis(path)

    # 2 = Discard Inductive Data（与 GUI 的 inductance_callback 一致）
    if int(p.induct_idx) == 2:
        mask = -entry.Z_double_prime > 0
        entry.freq = entry.freq[mask]
        entry.Z_prime = entry.Z_prime[mask]
        entry.Z_double_prime = entry.Z_double_prime[mask]
        entry.Z_exp = entry.Z_prime + 1j * entry.Z_double_prime
    entry.tau = 1 / entry.freq
    entry.tau_fine = np.logspace(np.log10(entry.tau.min()) - 0.5,
                                 np.log10(entry.tau.max()) + 0.5,
                                 10 * entry.freq.shape[0])
    entry.method = "none"

    entry = simple_run(
        entry,
        rbf_type=p.discretization,
        data_used=p.data_used,
        induct_used=int(p.induct_idx),
        der_used=p.derivative,
        cv_type=p.param_select,
        reg_param=float(p.lambda_reg),
        shape_control=p.rbf_shape,
        coeff=float(p.fwhm),
    )

    if p.param_select == "custom":
        entry.lambda_value = float(p.lambda_reg)
    else:
        entry.lambda_value = basics.optimal_lambda(
            entry.A_re, entry.A_im, entry.b_re, entry.b_im, entry.M,
            p.data_used, int(p.induct_idx), -3, p.param_select)
    return entry


# ---------------------------------------------------------------- 出图
def save_figs(figdir, base, entry):
    os.makedirs(figdir, exist_ok=True)

    # DRT
    fig = Figure(figsize=(7.5, 6.5), dpi=100)
    FigureCanvasAgg(fig)
    ax = fig.add_subplot(111)
    ax.semilogx(entry.out_tau_vec, entry.gamma, "k", linewidth=3)
    ax.set_xlabel(r"$\tau/s$")
    ax.set_ylabel(r"$\gamma(\tau)/\Omega$")
    try:
        ymax = float(np.max(entry.gamma))
        if np.isfinite(ymax) and ymax > 0:
            ax.set_ylim([0.0, 1.1 * ymax])
    except Exception:
        pass
    ax.set_xlim([float(np.min(entry.out_tau_vec)), float(np.max(entry.out_tau_vec))])
    fig.tight_layout()
    fig.savefig(os.path.join(figdir, f"{base}_DRT.png"), dpi=200)

    # Nyquist（拟合 + 实验）
    fig = Figure(figsize=(7.5, 6.5), dpi=100)
    FigureCanvasAgg(fig)
    ax = fig.add_subplot(111)
    try:
        ax.plot(entry.mu_Z_re, -entry.mu_Z_im, "k", linewidth=2, label="Regressed")
        ax.plot(entry.Z_prime, -entry.Z_double_prime, "or", label="Exp")
        ax.legend(frameon=False, fontsize=12, loc="upper left")
    except Exception:
        ax.plot(entry.Z_prime, -entry.Z_double_prime, "or")
    ax.set_xlabel(r"$Z^{\prime}/\Omega$")
    ax.set_ylabel(r"$-Z^{\prime\prime}/\Omega$")
    ax.axis("equal")
    fig.tight_layout()
    fig.savefig(os.path.join(figdir, f"{base}_Nyquist.png"), dpi=200)



# ---------------------------------------------------------------- 批处理
def _load_meta(input_dir, files):
    """每个文件的序号 / 分组 / 电位：优先读联动清单，否则按文件顺序并从文件名里找电位。"""
    meta = {}
    mpath = os.path.join(input_dir, MANIFEST_NAME)
    if os.path.isfile(mpath):
        try:
            with open(mpath, encoding="utf-8") as fh:
                for it in json.load(fh).get("items", []):
                    meta[it["file"]] = dict(index=int(it["index"]), group=it.get("group", ""),
                                            voltage=float(it["voltage"]))
        except Exception:
            meta = {}
    for i, f in enumerate(files, 1):
        if f in meta:
            continue
        m = re.search(r"[-+]?\d+\.\d+", os.path.basename(f))
        meta[f] = dict(index=i, group=f.split("/")[0] if "/" in f else "",
                       voltage=float(m.group()) if m else float("nan"))
    return meta


def run_batch(input_dir, work, params: DRTParams, exts=(".txt", ".csv"), include_raw=False,
              log=print, progress=None, should_stop=None,
              recursive=False, subdirs=None, insitu_summary=False, origin=False):
    """
    处理 input_dir 下的数据文件，结果写到 work 目录（不打包）。
    origin=True 时另外输出 origin/DRT_Origin.py：在 Origin 里运行它就得到数据表和图（本机不需要 Origin）。
    返回 dict(ok, failed, stopped, seconds, files)。
    """
    files = list_input_files(input_dir, exts, recursive, subdirs)
    if not files:
        raise FileNotFoundError(f"文件夹里没有找到 {'/'.join(exts)} 数据文件：{input_dir}")

    outdir, figdir = os.path.join(work, "data_out"), os.path.join(work, "figures")
    os.makedirs(outdir); os.makedirs(figdir)
    keep = insitu_summary or origin
    meta = _load_meta(input_dir, files) if keep else {}

    ok, failed, lambdas, used_bases, records = [], [], {}, set(), []
    stopped = False
    t0 = time.time()
    total = len(files)
    if progress: progress(0, total)
    for i, f in enumerate(files, 1):
        if should_stop and should_stop():
            stopped = True
            log("已取消，正在打包已完成的结果…")
            break
        rel_dir, name = os.path.split(f)
        base = os.path.splitext(name)[0]
        if (rel_dir, base) in used_bases:            # a.txt 和 a.csv 同名时避免覆盖
            base = name.replace(".", "_")
        used_bases.add((rel_dir, base))
        log(f"[{i}/{total}] {f}")
        try:
            entry = run_one_file(os.path.join(input_dir, f), params)
            os.makedirs(os.path.join(outdir, rel_dir), exist_ok=True)
            np.savetxt(os.path.join(outdir, rel_dir, f"{base}_DRT.txt"),
                       np.column_stack([entry.out_tau_vec, entry.gamma]),
                       fmt="%.8e", delimiter="\t")
            save_figs(os.path.join(figdir, rel_dir), base, entry)
            lambdas[f] = entry.lambda_value
            ok.append(f)
            if keep:
                records.append(dict(
                    file=f, **meta[f],
                    tau=np.asarray(entry.out_tau_vec, dtype=float).ravel(),
                    gamma=np.asarray(entry.gamma, dtype=float).ravel(),
                    z_re=np.asarray(entry.Z_prime, dtype=float).ravel(),
                    z_im=np.asarray(entry.Z_double_prime, dtype=float).ravel()))
        except Exception as e:
            failed.append((f, f"{type(e).__name__}: {e}"))
            log(f"    ✗ 失败：{type(e).__name__}: {e}")
        if progress: progress(i, total)

    if include_raw:
        rawdir = os.path.join(work, "data")
        for f in files:
            dst = os.path.join(rawdir, os.path.dirname(f))
            os.makedirs(dst, exist_ok=True)
            shutil.copy2(os.path.join(input_dir, f), dst)

    summary_note = ""
    if insitu_summary and len(records) >= 2:
        try:
            log("正在生成原位汇总图表…")
            summary_note = write_insitu_summary(os.path.join(work, "summary"), records)
        except Exception as e:
            log(f"    ✗ 原位汇总生成失败：{type(e).__name__}: {e}")
            log(traceback.format_exc())

    if origin and records:
        try:
            from . import origin_export
            recs = sorted(records, key=lambda r: r["index"])
            tau, G, _ = _common_grid(recs)
            origin_export.write_origin_package(work, origin_export.pack_data(recs, tau, G))
            log(f"已输出 Origin 脚本：{origin_export.FOLDER}/{origin_export.SCRIPT_NAME}"
                "（在 Origin 里运行即可得到数据表和图，用法见同一文件夹里的说明）")
            summary_note += (f"\n{origin_export.FOLDER}/{origin_export.SCRIPT_NAME}：在 Origin 里运行，"
                             "得到整理好的数据表和图。")
        except Exception as e:
            log(f"    ✗ 没有输出 Origin 脚本：{type(e).__name__}: {e}")

    seconds = time.time() - t0
    _write_param_record(os.path.join(work, "parameters.txt"), input_dir, params,
                        ok, failed, lambdas, stopped, seconds, summary_note)
    if not ok:
        raise RuntimeError("所有文件都处理失败，没有生成压缩包。请查看日志里的错误信息。")
    return dict(ok=ok, failed=failed, stopped=stopped, seconds=seconds, files=files)


def zip_dir(src_root, zip_path):
    """把 src_root 下的全部内容打包（先写 .part 再改名，避免留下半个压缩包）。"""
    os.makedirs(os.path.dirname(os.path.abspath(zip_path)), exist_ok=True)
    tmp_zip = zip_path + ".part"
    with zipfile.ZipFile(tmp_zip, "w", zipfile.ZIP_DEFLATED) as zf:
        for dirpath, _, filenames in os.walk(src_root):
            for fn in sorted(filenames):
                full = os.path.join(dirpath, fn)
                zf.write(full, os.path.relpath(full, src_root))
    os.replace(tmp_zip, zip_path)


def process_folder(input_dir, zip_path, params: DRTParams, exts=(".txt", ".csv"),
                   include_raw=False, log=print, progress=None, should_stop=None,
                   recursive=False, subdirs=None, insitu_summary=False, origin=False):
    """
    处理 input_dir 下所有数据文件，结果打包到 zip_path。
    log(str)：日志回调；progress(done, total)：进度回调；should_stop()：返回 True 时中止。
    返回 dict(ok=[...], failed=[(文件, 错误)], zip_path=..., stopped=bool)
    """
    root_name = os.path.basename(os.path.abspath(input_dir).rstrip("\\/")) + "_DRT"
    tmp = tempfile.mkdtemp(prefix="drt_")
    try:
        work = os.path.join(tmp, root_name)
        os.makedirs(work)
        res = run_batch(input_dir, work, params, exts, include_raw, log, progress, should_stop,
                        recursive, subdirs, insitu_summary, origin)
        zip_dir(tmp, zip_path)
        log(f"完成：成功 {len(res['ok'])} 个，失败 {len(res['failed'])} 个，用时 {res['seconds']:.1f} s")
        log(f"压缩包：{zip_path}")
        return dict(ok=res["ok"], failed=res["failed"], zip_path=zip_path, stopped=res["stopped"])
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def _write_param_record(path, input_dir, p, ok, failed, lambdas, stopped, seconds, summary_note=""):
    names = {"induct_idx": f"{p.induct_idx} ({INDUCTANCE[int(p.induct_idx)]})"}
    with open(path, "w", encoding="utf-8") as fh:
        fh.write("pyDRTtools Simple Run 批处理记录\n")
        fh.write(f"时间: {time.strftime('%Y-%m-%d %H:%M:%S')}\n")
        fh.write(f"输入文件夹: {os.path.abspath(input_dir)}\n")
        fh.write(f"用时: {seconds:.1f} s{'（中途取消）' if stopped else ''}\n\n[参数]\n")
        for k, v in asdict(p).items():
            fh.write(f"{k} = {names.get(k, v)}\n")
        fh.write(f"\n[成功 {len(ok)} 个]  文件\tlambda\n")
        for f in ok:
            fh.write(f"{f}\t{lambdas.get(f)}\n")
        if failed:
            fh.write(f"\n[失败 {len(failed)} 个]\n")
            for f, err in failed:
                fh.write(f"{f}\t{err}\n")
        if summary_note:
            fh.write(f"\n[汇总]\n{summary_note.strip()}\n")


# ---------------------------------------------------------------- 原位汇总
def _common_grid(records):
    """把各条 DRT 放到同一个 tau 网格上。返回 (tau, G[n_rec, n_tau], 是否做了插值)。"""
    taus = [r["tau"] for r in records]
    same = all(len(t) == len(taus[0]) and np.allclose(t, taus[0], rtol=1e-9, atol=0) for t in taus)
    if same:
        return taus[0], np.vstack([r["gamma"] for r in records]), False
    lo = min(float(t.min()) for t in taus)
    hi = max(float(t.max()) for t in taus)
    tau = np.logspace(np.log10(lo), np.log10(hi), max(len(t) for t in taus))
    G = np.full((len(records), len(tau)), np.nan)
    for i, r in enumerate(records):
        order = np.argsort(r["tau"])
        lt, g = np.log10(r["tau"][order]), r["gamma"][order]
        G[i] = np.interp(np.log10(tau), lt, g, left=np.nan, right=np.nan)
    return tau, G, True


def _label(r):
    v = "" if not np.isfinite(r["voltage"]) else f" {r['voltage']:.4f}V"
    g = f" {r['group']}" if r["group"] else ""
    return f"#{r['index']}{g}{v}"


def _new_fig(w=8.5, h=6.5):
    fig = Figure(figsize=(w, h), dpi=100)
    FigureCanvasAgg(fig)
    return fig, fig.add_subplot(111)


def _overlay(path, tau, G, values, cbar_label, title):
    from matplotlib import cm, colors, colormaps
    fig, ax = _new_fig()
    vals = np.asarray(values, dtype=float)
    finite = vals[np.isfinite(vals)]
    lo, hi = (float(finite.min()), float(finite.max())) if finite.size else (0.0, 1.0)
    if hi <= lo:
        hi = lo + 1.0
    norm, cmap = colors.Normalize(lo, hi), colormaps["viridis"]
    for g, v in zip(G, vals):
        ax.semilogx(tau, g, color=cmap(norm(v)) if np.isfinite(v) else "0.5", linewidth=1.8)
    ax.set_xlabel(r"$\tau/s$")
    ax.set_ylabel(r"$\gamma(\tau)/\Omega$")
    ax.set_xlim([float(np.min(tau)), float(np.max(tau))])
    ymax = np.nanmax(G)
    if np.isfinite(ymax) and ymax > 0:
        ax.set_ylim([0.0, 1.1 * float(ymax)])
    ax.set_title(title)
    fig.colorbar(cm.ScalarMappable(norm=norm, cmap=cmap), ax=ax, label=cbar_label)
    fig.tight_layout()
    fig.savefig(path, dpi=200)


def write_insitu_summary(sumdir, records):
    """
    原位汇总：DRT_all.xlsx / .txt、DRT 叠加图（全部 + 各分组）、DRT_map(.png/_log.png)、Nyquist 叠加图。
    返回写进 parameters.txt 的一句说明。
    """
    from matplotlib import cm, colors, colormaps
    os.makedirs(sumdir, exist_ok=True)
    records = sorted(records, key=lambda r: r["index"])
    tau, G, interpolated = _common_grid(records)
    labels = [_label(r) for r in records]
    seq = np.array([r["index"] for r in records], dtype=float)
    volt = np.array([r["voltage"] for r in records], dtype=float)

    # 汇总表：第一列 tau，其余每列一条谱
    table = pd.DataFrame(G.T, columns=labels)
    table.insert(0, "tau (s)", tau)
    table.to_csv(os.path.join(sumdir, "DRT_all.txt"), sep="\t", index=False, float_format="%.8e")
    with pd.ExcelWriter(os.path.join(sumdir, "DRT_all.xlsx")) as xw:
        table.to_excel(xw, sheet_name="DRT", index=False)
        pd.DataFrame(dict(序号=[r["index"] for r in records], 分组=[r["group"] for r in records],
                          **{"电压(V)": volt}, 文件=[r["file"] for r in records],
                          **{"gamma峰值(Ω)": np.nanmax(G, axis=1),
                             "峰位tau(s)": tau[np.nanargmax(G, axis=1)]})
                     ).to_excel(xw, sheet_name="index", index=False)

    # 叠加图
    _overlay(os.path.join(sumdir, "DRT_overlay_all.png"), tau, G, seq, "Sequence #", "All spectra")
    groups = [g for g in dict.fromkeys(r["group"] for r in records) if g]
    for g in groups:
        idx = [i for i, r in enumerate(records) if r["group"] == g]
        if len(idx) < 2:
            continue
        use_v = np.isfinite(volt[idx]).all()
        _overlay(os.path.join(sumdir, f"DRT_overlay_{g}.png"), tau, G[idx],
                 volt[idx] if use_v else seq[idx], "E / V" if use_v else "Sequence #", g)

    # 二维图：x = tau，y = 测量顺序，颜色 = gamma（线性色标 + 对数色标各一张，后者便于看小峰）
    n = len(records)
    gmax = float(np.nanmax(G))
    for fname, norm in (("DRT_map.png", None),
                        ("DRT_map_log.png", colors.LogNorm(gmax * 1e-3, gmax) if gmax > 0 else None)):
        if fname.endswith("_log.png") and norm is None:
            continue
        fig, ax = _new_fig(9.0, max(4.5, min(11.0, 2.5 + 0.22 * n)))
        Gp = G if norm is None else np.clip(G, gmax * 1e-3, None)
        cmap = colormaps["viridis"].copy()
        cmap.set_bad("#D9DCE1")                            # 该谱的频率范围之外（没有数据）显示为灰色
        mesh = ax.pcolormesh(tau, np.arange(1, n + 1), np.ma.masked_invalid(Gp), shading="nearest",
                             cmap=cmap, norm=norm)
        ax.set_xscale("log")
        ax.set_xlabel(r"$\tau/s$")
        step = max(1, int(np.ceil(n / 24)))
        ticks = np.arange(1, n + 1, step)
        ax.set_yticks(ticks)
        ax.set_yticklabels([(f"{volt[i - 1]:.3f} V" if np.isfinite(volt[i - 1])
                             else f"#{records[i - 1]['index']}") for i in ticks])
        ax.set_ylabel("E (measurement order)")
        ax.invert_yaxis()
        prev = None
        for i, r in enumerate(records, 1):                 # 分组边界和分组名
            if r["group"] != prev:
                if prev is not None:
                    ax.axhline(i - 0.5, color="w", linewidth=1.2, linestyle="--")
                if r["group"]:
                    ax.text(0.012, i - 0.35, r["group"], color="w", fontsize=10, ha="left", va="top",
                            transform=ax.get_yaxis_transform())
                prev = r["group"]
        fig.colorbar(mesh, ax=ax, label=r"$\gamma(\tau)/\Omega$" + (" (log scale)" if norm is not None else ""))
        fig.tight_layout()
        fig.savefig(os.path.join(sumdir, fname), dpi=200)

    # Nyquist 叠加
    fig, ax = _new_fig()
    norm, cmap = colors.Normalize(float(seq.min()), float(max(seq.max(), seq.min() + 1))), colormaps["viridis"]
    for r in records:
        ax.plot(r["z_re"], -r["z_im"], "-o", markersize=2.5, linewidth=1.2, color=cmap(norm(r["index"])))
    ax.set_xlabel(r"$Z^{\prime}/\Omega$")
    ax.set_ylabel(r"$-Z^{\prime\prime}/\Omega$")
    ax.axis("equal")
    fig.colorbar(cm.ScalarMappable(norm=norm, cmap=cmap), ax=ax, label="Sequence #")
    fig.tight_layout()
    fig.savefig(os.path.join(sumdir, "Nyquist_overlay_all.png"), dpi=200)

    return (f"summary/ 共 {n} 条谱。" +
            ("各文件的 tau 网格不同，汇总表和汇总图已插值到统一的对数 tau 网格。" if interpolated
             else "各文件的 tau 网格相同，汇总表未做插值。"))
