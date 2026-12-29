# -*- coding: utf-8 -*-
"""
论文图：把已经画好的图复制一份，改成期刊常用的尺寸和字号，再存成 PNG / PDF / SVG。

- 只改外观（尺寸、字号、线宽、坐标框、背景），不碰数据，也不改传进来的那张图。
- 尺寸：单栏 8.5 cm，双栏 17 cm（多数期刊的单栏 8–9 cm、双栏 17–18 cm）。字号按最终印刷尺寸给，插入
  Word 时不缩放就是 7–8 pt。
- PDF 用 TrueType 字体（fonttype 42），在 Illustrator 里文字可以改；SVG 把文字转成轮廓，换电脑不会变字体。
- savefig() 供各导出函数使用：先照旧存 PNG，用户打开“另存论文图”时再多存一份 <原名>_论文图.<格式>。
"""
from __future__ import annotations

import pickle
from pathlib import Path

import matplotlib

WIDTHS_CM = {"single": 8.5, "double": 17.0}
WIDTH_LABELS = {"single": "单栏 8.5 cm", "double": "双栏 17 cm"}
FORMATS = ("pdf", "svg")
FONTS = ["Arial", "Microsoft YaHei", "SimHei", "DejaVu Sans"]     # 英文数字用 Arial，中文自动落到雅黑
SIZE_LABEL, SIZE_SMALL = 8.0, 7.0
FRAME = "#000000"
AUX = "aux"              # artist.set_gid(AUX)：只在屏幕和检查用的图里显示，不进论文图
_RC = {"axes.unicode_minus": False, "pdf.fonttype": 42, "ps.fonttype": 42, "svg.fonttype": "path",
       "mathtext.fontset": "custom", "mathtext.rm": "Arial", "mathtext.it": "Arial:italic", "mathtext.bf": "Arial:bold"}

_extra: tuple[str, ...] = ()


def set_paper_formats(formats) -> None:
    """导出结果时另存哪些格式的论文图；空 = 不另存（默认）。"""
    global _extra
    _extra = tuple(f for f in FORMATS if f in set(formats or ()))


def paper_formats() -> tuple[str, ...]:
    return _extra


def _ink(color) -> str:
    """灰、黑、白这类没有色相的颜色换成黑色；有颜色的照旧。"""
    from matplotlib.colors import to_rgb
    rgb = to_rgb(color)
    return FRAME if max(rgb) - min(rgb) < 0.16 else color


def _is_colorbar(ax) -> bool:
    return hasattr(ax, "_colorbar")


def panels(fig) -> int:
    """横向并排的子图个数（双 y 轴、色标不算）。"""
    cols = set()
    for ax in fig.axes:
        if _is_colorbar(ax) or not ax.get_visible():
            continue
        cols.add(round(ax.get_position().x0, 2))
    return max(1, len(cols))


def default_width(fig) -> str:
    return "double" if panels(fig) > 1 else "single"


def _restyle_legend(leg):
    for t in leg.get_texts():
        t.set_fontsize(SIZE_SMALL); t.set_color(FRAME)
    _thin(leg.get_lines())
    leg.get_title().set_fontsize(SIZE_SMALL)
    leg.get_title().set_color(FRAME)
    fr = leg.get_frame()
    fr.set_facecolor("white"); fr.set_edgecolor("none"); fr.set_alpha(0.8)


def _drop_aux(fig):
    """去掉只给看图用的东西（gid 为 "aux" 的标记、标题），以及它们的图例项。"""
    for ax in fig.axes:
        gone = set()
        for art in [*ax.lines, *ax.collections, *ax.texts]:
            if art.get_gid() == AUX:
                gone.add(art.get_label()); art.remove()
        for t in (ax.title, ax._left_title, ax._right_title):
            if t.get_gid() == AUX:
                t.set_text("")
        leg = ax.get_legend()
        if leg is not None and gone & {t.get_text() for t in leg.get_texts()}:
            keep = [(h, t.get_text()) for h, t in zip(leg.legend_handles, leg.get_texts()) if t.get_text() not in gone]
            loc, ncol = leg._loc, leg._ncols
            leg.remove()
            if keep:
                ax.legend(*zip(*keep), loc=loc, ncol=ncol, fontsize=SIZE_SMALL)


def _thin(lines):
    for ln in lines:
        ln.set_linewidth(min(max(ln.get_linewidth() * 0.65, 0.5), 1.2))
        ln.set_markersize(min(max(ln.get_markersize() * 0.65, 2.0), 3.5))
        ln.set_markeredgewidth(min(ln.get_markeredgewidth(), 0.7))


def _fit_figure_legends(fig):
    """图上方的公共图例：太宽就减少列数，返回它占掉的高度比例。"""
    top = 1.0
    for leg in list(fig.legends):
        for _ in range(12):
            fig.canvas.draw()
            box = leg.get_window_extent().transformed(fig.transFigure.inverted())
            if box.width <= 0.99 or leg._ncols <= 1:
                break
            handles, labels = leg.legend_handles, [t.get_text() for t in leg.get_texts()]
            ncol = leg._ncols - 1
            leg.remove()
            leg = fig.legend(handles, labels, loc="upper center", ncol=ncol, fontsize=SIZE_SMALL, frameon=False,
                             handletextpad=0.3, columnspacing=1.0)
            _fonts(fig)
        top = min(top, box.y0 - 0.005)
    return max(top, 0.5)


def _fonts(fig):
    from matplotlib.text import Text
    for t in fig.findobj(Text):
        s = t.get_text()
        # 带公式（$…$）的文字只用列表里第一个字体，不会自动换字体：里面有中文时要把雅黑放前面
        t.set_fontfamily(FONTS[1:] if "$" in s and any(ord(c) > 0x2E7F for c in s) else FONTS)
        t.set_math_fontfamily("custom")                    # 上下标和公式也用 Arial（见 _RC）


def _trim_equal_axes(fig):
    """横纵等比例的图（Nyquist）：去掉为了凑满画布多留的空白。放大看局部时范围不变。"""
    for ax in fig.axes:
        if ax.get_aspect() == "auto" or ax.get_adjustable() != "datalim" or ax.name == "3d":
            continue
        box = ax.dataLim
        for get, put, lo, hi in ((ax.get_xlim, ax.set_xlim, box.x0, box.x1), (ax.get_ylim, ax.set_ylim, box.y0, box.y1)):
            a, b = get()
            pad = 0.06 * (hi - lo)
            new = (max(a, lo - pad), min(b, hi + pad)) if a < b and hi > lo else (a, b)
            if new[1] > new[0]:
                put(*new)
        ax.set_adjustable("box")


def _layout(fig):
    """排版并定下来，之后存不同格式时位置不再变。"""
    from matplotlib.layout_engine import ConstrainedLayoutEngine
    was = fig.get_layout_engine()
    top = _fit_figure_legends(fig) if fig.legends else 1.0
    # 已经有色标的图不能换排版引擎（matplotlib 的限制）：原来是 constrained 就继续用，否则用 tight_layout
    if isinstance(was, ConstrainedLayoutEngine) or not any(_is_colorbar(ax) for ax in fig.axes):
        fig.set_layout_engine("constrained", w_pad=0.03, h_pad=0.03, rect=(0, 0, 1, top))
        fig.canvas.draw()
        fig.set_layout_engine("none")
    else:
        fig.set_layout_engine("none")
        fig.tight_layout(pad=0.4, w_pad=0.8, h_pad=0.8, rect=(0, 0, 1, top))


def paper_figure(fig, width: str = "single", ratio: float | None = None):
    """返回一张新的 Figure：论文尺寸和字号。ratio 是高 / 宽，不给时按原图比例（限制在 0.35–1.1）。"""
    from matplotlib.backends.backend_agg import FigureCanvasAgg
    from matplotlib.collections import PathCollection

    with matplotlib.rc_context(_RC):
        new = pickle.loads(pickle.dumps(fig))            # 复制一份；画布和鼠标事件不会带过来
        FigureCanvasAgg(new)
        w0, h0 = fig.get_size_inches()
        n = panels(new)
        _drop_aux(new)
        if n == 1 and sum(not _is_colorbar(ax) for ax in new.axes) == 1:      # 单幅图的标题写在图注里
            for t in (new.axes[0].title, new.axes[0]._left_title, new.axes[0]._right_title):
                t.set_text("")
        r = ratio if ratio else min(max(h0 / w0, 0.35), 1.1)
        w = WIDTHS_CM[width] / 2.54
        if width == "single" and n > 1 and ratio is None:      # 并排的子图挤进单栏：加高一点
            r = min(max(r, 0.62), 1.1)
        new.set_dpi(100)
        new.set_size_inches(w, w * r)
        new.patch.set_facecolor("white"); new.patch.set_alpha(1.0)
        for ax in new.axes:
            ax.patch.set_facecolor("white")
            for sp in ax.spines.values():
                sp.set_color(FRAME); sp.set_linewidth(0.6)
            bar = _is_colorbar(ax)
            ax.grid(False, which="both")
            for axis in (ax.xaxis, ax.yaxis):              # 双 y 轴用颜色区分左右时保留颜色，其余一律黑色
                ticks = axis.get_ticklabels()
                axis.set_tick_params(which="both", color=FRAME, labelcolor=_ink(ticks[0].get_color() if ticks else FRAME))
                axis.label.set_color(_ink(axis.label.get_color()))
            ax.tick_params(which="both", labelsize=SIZE_SMALL, width=0.6, direction="in", pad=2.5)
            ax.tick_params(which="major", length=2.8)
            ax.tick_params(which="minor", length=1.6)
            for lab in (ax.xaxis.label, ax.yaxis.label):
                lab.set_fontsize(SIZE_LABEL)
            ax.xaxis.labelpad = ax.yaxis.labelpad = 2.5
            ax.xaxis.get_offset_text().set(fontsize=SIZE_SMALL, color=FRAME)
            ax.yaxis.get_offset_text().set(fontsize=SIZE_SMALL, color=FRAME)
            for t in (ax.title, ax._left_title, ax._right_title):
                t.set_fontsize(SIZE_LABEL); t.set_color(FRAME)
            for t in ax.texts:
                t.set_fontsize(min(t.get_fontsize(), SIZE_SMALL))
            if not bar:
                _thin(ax.lines)
                for col in ax.collections:
                    if isinstance(col, PathCollection) and len(col.get_sizes()):
                        col.set_sizes(col.get_sizes() * 0.42)
            if ax.get_legend() is not None:
                _restyle_legend(ax.get_legend())
        for leg in new.legends:
            _restyle_legend(leg)
        if new._suptitle is not None:
            new._suptitle.set_fontsize(SIZE_LABEL); new._suptitle.set_color(FRAME)
        _fonts(new)
        _trim_equal_axes(new)
        _layout(new)
    return new


def save_paper(fig, path, width: str | None = None, dpi: int = 600) -> str:
    """按扩展名存一张论文图（.png / .pdf / .svg / .tif）。"""
    path = Path(path)
    new = paper_figure(fig, width or default_width(fig))
    kw = {"pil_kwargs": {"compression": "tiff_lzw"}} if path.suffix.lower() in (".tif", ".tiff") else {}
    with matplotlib.rc_context(_RC):
        new.savefig(path, dpi=dpi, facecolor="white", **kw)
    return str(path)


def paper_png(fig, width: str = "single", dpi: int = 600) -> bytes:
    """复制到剪贴板用的 PNG（带 dpi 信息，贴进 Word 就是实际尺寸）。"""
    import io
    buf = io.BytesIO()
    new = paper_figure(fig, width)
    with matplotlib.rc_context(_RC):
        new.savefig(buf, format="png", dpi=dpi, facecolor="white")
    return buf.getvalue()


def savefig(fig, path, **kw) -> None:
    """代替 fig.savefig：照旧存图；打开了“另存论文图”时，再存 <原名>_论文图.<格式>。"""
    fig.savefig(path, **kw)
    if not _extra:
        return
    p = Path(path)
    try:
        new = paper_figure(fig, default_width(fig))
        with matplotlib.rc_context(_RC):
            for ext in _extra:
                new.savefig(p.with_name(f"{p.stem}_论文图.{ext}"), facecolor="white")
    except Exception as e:                                # 论文图是附带的，出错不能连累正式结果
        p.with_name(f"{p.stem}_论文图没有存成.txt").write_text(f"{type(e).__name__}: {e}\n", encoding="utf-8")
