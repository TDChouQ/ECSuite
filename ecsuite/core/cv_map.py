# -*- coding: utf-8 -*-
"""
不同扫速 CV：按圈挑选，并整理成“电位 – 扫速 – 电流”热图（等高线图）的数据。不依赖界面。

一个扫速常连着测 2～3 圈，画图和算扩散系数时每个扫速只用其中一圈。流程：
    loops = load_loops(files)                    # 每圈一条，Segment 编号和“CV 分段导出”一致
    assign_rates(loops, [0.1, 0.2, 0.5], 3)      # 东华文件里没有扫速：按测量顺序，每 3 圈对应一个扫速（mV/s）；圈数也可以是列表
    pick(loops, "last")                          # 每个扫速取最后一圈；也可以直接改 loop.selected
    export_cv_map(loops, out_dir, name)          # Excel + PNG + Origin 脚本，打包成 ZIP

热图的样子照电池回收文献里的常见画法：一张图分上下两半，共用电位轴；上半是还原（电位降低），下半是氧化（电位升高），
每一半的扫速都从下往上增大。两种配色：红蓝（还原红、氧化蓝、零电流白）和彩虹（只看强弱）。
两个实测扫速之间的部分是线性插值，不是测量值；Excel 里只写实测扫速。
"""
import tempfile
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

import numpy as np
from pandas import DataFrame, ExcelWriter

from . import cv
from .chi_io import split_sweeps
from .readers import detect_format

N_E = 400          # 热图电位方向的点数
N_HALF = 60        # 每一半沿扫速方向的行数（插值后）
N_GAP = 4          # 两半之间留白的行数
FULL_RANGE = 0.8   # 升、降两个方向都扫过这一比例的电位范围，才算完整的一圈
SCRIPT_NAME = "CV_Origin.py"
KINDS = {"anodic": "氧化", "cathodic": "还原"}

# 64 级色表，PNG、界面和 Origin 用同一份。RDBU：红 → 白 → 蓝（matplotlib RdBu）；RAINBOW：蓝 → 绿 → 黄 → 红（turbo）
RDBU = "#67001f #730421 #7f0823 #8a0b25 #960f27 #a21328 #ae172a #b61f2e #bb2a34 #c13639 #c6413e #cc4c44 #d25849 #d7634f #dc6e57 #e17860 #e6866a #eb9172 #f09c7b #f4a683 #f6af8e #f7b799 #f8bfa4 #fac8af #fbd0b9 #fdd9c4 #fcdecd #fbe3d4 #fae7dc #f9ebe3 #f9f0eb #f8f4f2 #f3f5f6 #edf2f5 #e7f0f4 #e1edf3 #dbeaf2 #d5e7f1 #cfe4ef #c5dfec #bbdaea #b1d5e7 #a7d0e4 #9dcbe1 #93c6de #87beda #7bb6d6 #6eaed2 #5fa5cd #529dc8 #4695c4 #3f8ec0 #3a87bd #3480b9 #2f79b5 #2a71b2 #246aae #1f63a8 #1b5a9c #175290 #124984 #0e4179 #09386d #053061".split()
RAINBOW = "#30123b #351e58 #392a73 #3d358b #4040a2 #424bb5 #4456c7 #4661d6 #466be3 #4776ee #4680f6 #458afc #4294ff #3d9efe #37a8fa #2fb2f4 #27bee9 #20c7df #1bd0d5 #18d7ca #18dec0 #1ae4b6 #20eaac #2aefa1 #35f394 #43f787 #52fa7a #61fc6c #71fe5f #80ff53 #8fff49 #9cfe40 #a9fb39 #b4f836 #bef434 #c8ef34 #d2e935 #dbe236 #e3db38 #ebd339 #f1cb3a #f6c33a #faba39 #fcb136 #fea732 #fe9b2d #fe9029 #fc8423 #f9751d #f56918 #f15d13 #ec530f #e7490c #e14109 #da3907 #d23105 #ca2a04 #c12302 #b71d02 #ac1701 #a11201 #950d01 #880802 #7a0403".split()


class SelectError(ValueError):
    """选圈或扫速填写有问题（界面上直接提示这句话）。"""


@dataclass
class Loop:
    seg: int                        # Segment 编号，和 CV 分段导出的 SegmentN 一致
    file: str                       # 来源文件名
    e: np.ndarray                   # V
    i: np.ndarray                   # A
    rate: Optional[float] = None    # mV/s
    complete: bool = True           # 升、降两个方向都扫完整了
    selected: bool = False

    @property
    def i_max(self) -> float:
        return float(np.max(self.i))

    @property
    def i_min(self) -> float:
        return float(np.min(self.i))


def _branches(e, i):
    """把一圈拆成电位升高 / 降低两支，各自按电位排好、合并重复电位。返回 {"anodic": (e, i), "cathodic": (e, i)}。"""
    parts = {"anodic": [], "cathodic": []}
    for a, b in split_sweeps(e):
        if b - a >= 2 and e[b - 1] != e[a]:
            parts["anodic" if e[b - 1] > e[a] else "cathodic"].append((e[a:b], i[a:b]))
    out = {}
    for kind, items in parts.items():
        if not items:
            continue
        ee, ii = np.concatenate([x[0] for x in items]), np.concatenate([x[1] for x in items])
        u, inv = np.unique(ee, return_inverse=True)
        out[kind] = (u, np.bincount(inv, weights=ii) / np.bincount(inv))
    return out


def load_loops(paths, log=print) -> list[Loop]:
    """读取一个东华 CV 文件，或一个 / 多个辰华 CV 文件，返回每一圈。辰华的扫速从文件头读取，东华的留空。"""
    files = [Path(p) for p in ([paths] if isinstance(paths, (str, Path)) else paths)]
    if not files:
        raise SelectError("没有选择 CV 文件。")
    chi = [detect_format(p) == "chi" for p in files]
    if len(files) > 1 and not all(chi):
        raise SelectError("一次选多个文件只支持辰华（CHI）CV 文本文件。")
    raw = []
    if chi[0]:
        seg = 1
        for p, rate, segs in cv.load_chi_files_by_rate(files, log):
            for _, df in segs:
                raw.append((seg, p.name, None if rate is None else float(rate) * 1000, df))
                seg += 1
    else:
        raw = [(n, files[0].name, None, df) for n, df in cv.read_donghua_cv_segments(files[0], log_fn=log)]
    loops = []
    for seg, name, rate, df in raw:
        a = df.to_numpy(dtype=float)[:, :2]
        a = a[np.isfinite(a).all(axis=1)]
        if len(a):
            loops.append(Loop(seg, name, a[:, 0], a[:, 1], None if rate is None else float(f"{rate:.6g}")))
    if not loops:
        raise SelectError("没有读到有效的 CV 数据。")
    # 完整与否按同一文件里最宽的电位范围判断：东华的第一段常是从开路电位到起始电位的一小段
    for name in {lp.file for lp in loops}:
        group = [lp for lp in loops if lp.file == name]
        full = max(np.ptp(lp.e) for lp in group)
        for lp in group:
            br = _branches(lp.e, lp.i)
            lp.complete = full > 0 and len(br) == 2 and all(np.ptp(b[0]) >= FULL_RANGE * full for b in br.values())
    return loops


def assign_rates(loops, rates, per_rate) -> list[str]:
    """按测量顺序给完整的圈分配扫速（mV/s）。per_rate 是每个扫速的圈数：一个整数，或和 rates 一一对应的列表
    （如第一个扫速 3 圈、其余 2 圈）。返回提示（圈数对不上时）。"""
    rates = [float(r) for r in rates]
    if not rates or any(not np.isfinite(r) or r <= 0 for r in rates):
        raise SelectError("扫速要填大于 0 的数，单位 mV/s，用空格分开。")
    if len(set(rates)) != len(rates):
        raise SelectError("扫速有重复，请检查。")
    counts = [int(n) for n in per_rate] if isinstance(per_rate, (list, tuple)) else [int(per_rate)]
    if len(counts) == 1:
        counts *= len(rates)
    if len(counts) != len(rates):
        raise SelectError(f"填了 {len(rates)} 个扫速，但圈数填了 {len(counts)} 个。圈数填一个数，或和扫速一样多。")
    if min(counts) < 1:
        raise SelectError("每个扫速的圈数至少是 1。")
    order = [r for r, n in zip(rates, counts) for _ in range(n)]
    full = [lp for lp in loops if lp.complete]
    for lp in loops:
        lp.rate = None
    for lp, r in zip(full, order):
        lp.rate = r
    if len(full) != len(order):
        return [f"文件里有 {len(full)} 圈完整的 CV，按填的扫速和圈数应为 {len(order)} 圈，请核对表里每一圈的扫速。"]
    return []


def pick(loops, which="last") -> list[str]:
    """每个扫速选一圈：which = "last"（最后一圈）、"first" 或第几圈（从 1 起）。不完整、没有扫速的圈不选。返回提示。"""
    if which not in ("last", "first") and (isinstance(which, bool) or not isinstance(which, int) or which < 1):
        raise SelectError(f"不认识的选圈方式：{which!r}")
    groups = {}
    for lp in loops:
        lp.selected = False
        if lp.complete and lp.rate is not None:
            groups.setdefault(lp.rate, []).append(lp)
    notes = []
    for rate, items in sorted(groups.items()):
        k = {"last": len(items), "first": 1}.get(which, which)
        if k > len(items):
            notes.append(f"{rate:g} mV/s 只有 {len(items)} 圈，没有第 {k} 圈，改用最后一圈。")
            k = len(items)
        items[k - 1].selected = True
    return notes


def select_segments(loops, segs) -> None:
    """按 Segment 编号选圈，其余取消。"""
    segs = set(int(s) for s in segs)
    missing = sorted(segs - {lp.seg for lp in loops})
    if missing:
        raise SelectError(f"没有这些 Segment：{', '.join(map(str, missing))}")
    for lp in loops:
        lp.selected = lp.seg in segs


def loop_number(loops, lp) -> Optional[int]:
    """这一圈是它那个扫速的第几圈（从 1 起）；没有扫速或不完整时为 None。"""
    if lp.rate is None or not lp.complete:
        return None
    return [x.seg for x in loops if x.complete and x.rate == lp.rate].index(lp.seg) + 1


def chosen(loops) -> tuple[list[Loop], list[str]]:
    """用来画热图和算扩散系数的圈：每个扫速一圈，按扫速升序。同一扫速选了多圈时用编号最大的。返回 (圈, 提示)。"""
    sel = [lp for lp in loops if lp.selected]
    if not sel:
        raise SelectError("还没有选圈。")
    no_rate = [lp.seg for lp in sel if lp.rate is None]
    if no_rate:
        raise SelectError(f"Segment {', '.join(map(str, no_rate))} 还没有填扫速。")
    partial = [lp.seg for lp in sel if not lp.complete]
    if partial:
        raise SelectError(f"Segment {', '.join(map(str, partial))} 不是完整的一圈，不能画热图，请取消勾选。")
    by_rate, notes = {}, []
    for lp in sel:
        by_rate.setdefault(lp.rate, []).append(lp)
    for rate, items in sorted(by_rate.items()):
        if len(items) > 1:
            notes.append(f"{rate:g} mV/s 选了 {len(items)} 圈，热图只用 Segment {items[-1].seg}；曲线图都画。")
    return [by_rate[r][-1] for r in sorted(by_rate)], notes


def diffusion_lists(loops) -> dict:
    """选中的圈换成扩散系数页要的两个列表（扫速 V/s、Segment）。"""
    from .methods.protocol import fmt_num
    items, _ = chosen(loops)
    return dict(v_text=" ".join(fmt_num(float(f"{lp.rate / 1000:.6g}")) for lp in items),
                seg_text=" ".join(str(lp.seg) for lp in items))


def _nice_max(v: float) -> float:
    """色标上限取整齐的数，让色标刻度好读。"""
    if not v > 0:
        return 1.0
    k = 10.0 ** np.floor(np.log10(v))
    return float(f"{next(m for m in (1, 1.2, 1.4, 1.6, 1.8, 2, 2.2, 2.4, 2.6, 2.8, 3.2, 3.6, 4, 4.4, 4.8, 5.2, 5.6, 6, 6.4, 7.2, 8, 8.8, 10) if m * k >= v * (1 - 1e-9)) * k:.6g}")


def _ticks(rates) -> list:
    """[(行号, 文字)]：每一半里实测扫速所在的行。挨得太近时只留刻度、不写文字（最低和最高总是写）。"""
    at = [int(round(x)) for x in (rates - rates[0]) / (rates[-1] - rates[0]) * (N_HALF - 1)]
    texts, last = [], -99
    for k, (t, v) in enumerate(zip(at, rates)):
        end = k in (0, len(at) - 1)
        show = end or (t - last >= 6 and at[-1] - t >= 6)
        texts.append(f"{v:g}" if show else "")
        last = t if show else last
    return [(t + off, s) for off in (0, N_HALF + N_GAP) for t, s in zip(at, texts)]


def build_map(loops) -> dict:
    """返回 dict(rates, segs, curves, branches, e, pos, z, vmax, ticks, notes)。电流单位 mA，扫速单位 mV/s。
    - branches[kind] = (电位, 电流)，电流每行一个实测扫速，没有插值
    - z：热图数据，行从下往上是 氧化（低 → 高扫速）、留白（NaN）、还原（低 → 高扫速）；pos 是各行的纵坐标
    - ticks：[(纵坐标, 扫速文字)]，标出实测扫速的位置
    """
    items, notes = chosen(loops)
    if len(items) < 2:
        raise SelectError("热图至少需要两个不同的扫速。")
    rates = np.array([lp.rate for lp in items])
    br = {k: [_branches(lp.e, lp.i)[k] for lp in items] for k in KINDS}
    both = [b for v in br.values() for b in v]
    lo, hi = max(b[0][0] for b in both), min(b[0][-1] for b in both)
    if hi <= lo:
        raise SelectError("选中的几圈电位范围没有重叠，不能画在一张热图里。")
    e = np.linspace(lo, hi, N_E)
    y = np.linspace(rates[0], rates[-1], N_HALF)
    halves, branches = {}, {}
    for kind in KINDS:
        cur = np.array([np.interp(e, b[0], b[1]) for b in br[kind]]) * 1000
        branches[kind] = (e, cur)
        halves[kind] = np.array([np.interp(y, rates, cur[:, j]) for j in range(N_E)]).T
    z = np.vstack([halves["anodic"], np.full((N_GAP, N_E), np.nan), halves["cathodic"]])
    curves = sorted((lp for lp in loops if lp.selected), key=lambda lp: (lp.rate, lp.seg))
    return dict(rates=rates, segs=[lp.seg for lp in items], curves=curves, branches=branches, e=e,
                pos=np.arange(len(z), dtype=float), z=z, vmax=_nice_max(float(np.nanmax(np.abs(z)))), ticks=_ticks(rates), notes=notes)


def strength(z):
    """彩虹配色用的强度：氧化取 I、还原取 −I，方向相反的部分记 0（只看峰的强弱，不分正负）。"""
    out = np.array(z, dtype=float)
    out[N_HALF + N_GAP:] *= -1
    return np.where(np.isnan(out), np.nan, np.maximum(out, 0.0))


def curve_label(lp, curves) -> str:
    """曲线图例：扫速；同一扫速选了多圈时加上 Segment 编号。"""
    many = sum(x.rate == lp.rate for x in curves) > 1
    return f"{lp.rate:g} mV/s" + (f" (Segment {lp.seg})" if many else "")


def draw_map(fig, m, colors=None) -> None:
    """在 matplotlib Figure 上画三联图：选中的 CV 曲线、红蓝热图、彩虹热图。界面预览和 PNG 共用；colors 是界面主题的配色。"""
    from matplotlib.colors import ListedColormap
    rdbu, rainbow = ListedColormap(RDBU), ListedColormap(RAINBOW)
    fig.clear()
    ax, *maps = fig.subplots(1, 3)
    curves, rates = m["curves"], m["rates"]
    for lp in curves:
        ax.plot(lp.e, lp.i * 1000, lw=1.2, color=rainbow(0.1 + 0.8 * (lp.rate - rates[0]) / (rates[-1] - rates[0])),
                label=curve_label(lp, curves))
    ax.set_xlabel("E (V)")
    ax.set_ylabel("I (mA)")
    ax.legend(fontsize=7, frameon=False)
    for ax, z, cmap, vmin, title in ((maps[0], m["z"], rdbu, -m["vmax"], "I (mA)"),
                                     (maps[1], strength(m["z"]), rainbow, 0.0, "|I| (mA)")):
        im = ax.pcolormesh(m["e"], m["pos"], np.ma.masked_invalid(z), cmap=cmap, vmin=vmin, vmax=m["vmax"],
                           shading="nearest", rasterized=True)
        ax.set_yticks([t for t, _ in m["ticks"]], [s for _, s in m["ticks"]], fontsize=8)
        ax.set_xlabel("E (V)")
        ax.set_ylabel("Scan rate (mV/s)")
        dark = "k" if cmap is rdbu else "w"
        ax.text(0.98, 0.98, "Reduction", transform=ax.transAxes, ha="right", va="top", fontsize=9, color=dark)
        ax.text(0.98, 0.02, "Oxidation", transform=ax.transAxes, ha="right", va="bottom", fontsize=9, color=dark)
        fig.colorbar(im, ax=ax, label=title)
    if colors:
        fig.set_facecolor(colors["bg"])
        for ax in fig.axes:
            ax.set_facecolor(colors["bg"])
            ax.tick_params(colors=colors["fg"])
            ax.xaxis.label.set_color(colors["fg"])
            ax.yaxis.label.set_color(colors["fg"])
            for sp in ax.spines.values():
                sp.set_color(colors["grid"])
            if ax.get_legend():
                for t in ax.get_legend().get_texts():
                    t.set_color(colors["fg"])


def pack_origin(m) -> dict:
    """整理成 Origin 脚本里内嵌的数据（JSON）。"""
    def lst(a, digits=6):
        return [float(f"{v:.{digits}g}") if np.isfinite(v) else None for v in np.asarray(a, dtype=float)]
    return dict(
        rates=lst(m["rates"]), e=lst(m["e"]), pos=lst(m["pos"]), ticks=m["ticks"], vmax=m["vmax"],
        half=N_HALF, gap=N_GAP, signed=[lst(r, 5) for r in m["z"]], strength=[lst(r, 5) for r in strength(m["z"])],
        rdbu=RDBU, rainbow=RAINBOW,
        curves=[dict(label=curve_label(lp, m["curves"]), rate=float(lp.rate), seg=lp.seg,
                     e=lst(lp.e), i=lst(lp.i * 1000)) for lp in m["curves"]])


README_TEXT = """用 Origin 打开不同扫速 CV 的热图（需要 Origin 2021 及以上，不需要另外安装任何东西）

1. 把压缩包解压，记下 CV_Origin.py 的完整路径
2. 打开 Origin，新建一个空项目
3. 菜单 Window → Script Window，输入下面这一行后回车（路径换成你自己的）：

       run -pyf "D:\\你的文件夹\\origin\\CV_Origin.py"

4. 等几秒到几十秒，工作簿和图就建好了，自己另存为 .opju 即可

脚本只往当前项目里添加工作簿和图，不会新建、关闭或保存项目，也不会改动已有的内容。

会得到：
  图 CV_curves            选中的各圈 CV 叠加
  图 CV_map               热图，红蓝配色：还原红、氧化蓝、零电流白
  图 CV_map_rainbow       热图，彩虹配色：只看峰的强弱
  工作簿 CV_curves        选中各圈的 E、I
  工作簿 CV_map、CV_map_rainbow、CV_map_ticks    画热图用的数据，分析请用 CV_map.xlsx

热图上半是还原（电位降低），下半是氧化（电位升高），每一半的扫速都从下往上增大。
纵轴刻度是实测的扫速，刻度之间是线性插值。
"""


def export_cv_map(loops, out_dir, name, log=print) -> dict:
    """导出 out_dir/<name>_CV热图.zip：CV_map.xlsx、CV_map.png、origin/CV_Origin.py。返回 dict(zip_path, segs, rates, notes)。"""
    from matplotlib.backends.backend_agg import FigureCanvasAgg
    from matplotlib.figure import Figure
    from .figio import savefig
    from .origin_export import write_origin_package

    m = build_map(loops)
    for n in m["notes"]:
        log(n)
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    zip_path = out_dir / f"{name}_CV热图.zip"
    with tempfile.TemporaryDirectory(prefix="cv_map_") as tmp:
        tmp = Path(tmp)
        used = set(m["segs"])
        with ExcelWriter(tmp / "CV_map.xlsx") as xw:
            DataFrame([{"Segment": lp.seg, "文件": lp.file, "扫速 (mV/s)": lp.rate, "该扫速第几圈": loop_number(loops, lp),
                        "用于热图": "是" if lp.seg in used else "否", "最大电流 (mA)": lp.i_max * 1000,
                        "最小电流 (mA)": lp.i_min * 1000} for lp in m["curves"]]).to_excel(xw, sheet_name="选中的圈", index=False)
            cols = {}
            for lp in m["curves"]:
                tag = f"{lp.rate:g} mV/s Seg{lp.seg}"
                cols[f"E (V) {tag}"] = lp.e
                cols[f"I (mA) {tag}"] = lp.i * 1000
            n = max(len(v) for v in cols.values())
            DataFrame({k: np.pad(v, (0, n - len(v)), constant_values=np.nan) for k, v in cols.items()}
                      ).to_excel(xw, sheet_name="曲线", index=False)
            for kind, title in KINDS.items():
                e, cur = m["branches"][kind]
                DataFrame(cur.T, columns=[f"{r:g} mV/s" for r in m["rates"]], index=e).rename_axis(
                    "E (V)").to_excel(xw, sheet_name=f"{title} I(mA)")
        fig = Figure(figsize=(14, 4.2), layout="constrained")
        FigureCanvasAgg(fig)
        draw_map(fig, m)
        savefig(fig, tmp / "CV_map.png", dpi=200)
        write_origin_package(str(tmp), pack_origin(m), template="cv_origin_script.py",
                             script_name=SCRIPT_NAME, readme_text=README_TEXT)
        with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            for f in sorted(tmp.rglob("*")):
                if f.is_file():
                    zf.write(f, arcname=str(f.relative_to(tmp)))
    log(f"完成：{zip_path}（{len(m['rates'])} 个扫速，Segment {', '.join(map(str, m['segs']))}）")
    return dict(zip_path=str(zip_path), segs=m["segs"], rates=[float(r) for r in m["rates"]], notes=m["notes"])
