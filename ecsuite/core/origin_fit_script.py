# -*- coding: utf-8 -*-
r"""
ECSuite 生成的 EIS 等效电路拟合 Origin 脚本：在 Origin 2021+ 里运行，得到整理好的参数表、拟合曲线和图。

用法（需要 Origin 2021 及以上，不需要另外安装任何东西）：
    1. 打开 Origin，新建一个空项目
    2. 菜单 Window → Script Window，输入下面这一行后回车（路径换成本文件的实际位置）：
           run -pyf "D:\你的文件夹\origin\EIS_Fit_Origin.py"
    3. 等几秒钟，工作簿和图就建好了，自己另存为 .opju 即可

脚本只往当前项目里添加工作簿和图，不会新建、关闭或保存项目，也不会改动已有的内容。

建好的内容：
    工作簿 拟合参数   工作表 params（全部谱图的拟合参数、误差%、统计量与派生量）；
                      有电位且 >= 2 条谱时附带工作表 trend（主要电阻随电位变化数据）
    工作簿 拟合曲线   每条谱 5 列：f、Z'、-Z''、Z'_fit、-Z''_fit
    图 Nyquist_fit    实测散点 + 拟合曲线（viridis 按测量顺序着色）
    图 参数趋势       有电位且 >= 2 条谱时生成，每个主要电阻一条线（charge / discharge 分开）
"""
import math

# 导出时下面这一行会换成本次的 EIS 拟合结果
DATA_JSON = None  # @@DATA@@


def spectrum_label(s):
    v = "" if s.get("voltage") is None else f" {s['voltage']:.4f}V"
    g = f" {s['group']}" if s.get("group") else ""
    return f"#{s['index']}{g}{v}"


# matplotlib 的 viridis 色表（64 级），让 Origin 里的配色与程序自己出的 PNG 一致
VIRIDIS = ['#440154', '#46075a', '#470d60', '#471365', '#48186a', '#481d6f', '#482374', '#482878', '#472d7b', '#46327e', '#453781', '#443b84', '#424086', '#404588', '#3e4989', '#3d4e8a', '#3a538b', '#38588c', '#365c8d', '#34608d', '#32648e', '#31688e', '#2f6c8e', '#2d708e', '#2c738e', '#2a778e', '#297b8e', '#277f8e', '#26828e', '#24868e', '#238a8d', '#218e8d', '#20928c', '#1f968b', '#1f9a8a', '#1f9e89', '#1fa187', '#21a585', '#23a983', '#26ad81', '#2ab07f', '#2fb47c', '#35b779', '#3bbb75', '#42be71', '#4ac16d', '#52c569', '#5ac864', '#65cb5e', '#6ece58', '#77d153', '#81d34d', '#8bd646', '#95d840', '#a0da39', '#aadc32', '#b5de2b', '#c0df25', '#cae11f', '#d5e21a', '#dfe318', '#eae51a', '#f4e61e', '#fde725']

# 趋势图分组与主要电阻配色（Nature NPG 风格，charge/discharge 可区分）
_TREND_COLORS = [
    "#E64B35", "#4DBBD5", "#00A087", "#3C5488",
    "#F39B7F", "#8491B4", "#91D1C2", "#DC0000",
    "#7E6148", "#B09C85",
]
_GROUP_SYMBOLS = {
    "initial": 1,     # 方形
    "charge": 2,      # 圆形
    "discharge": 3,   # 上三角
}


def viridis(x):
    """x 在 0–1 之间，返回 viridis 颜色（'#rrggbb'）。"""
    x = 0.0 if x != x else min(1.0, max(0.0, x))
    return VIRIDIS[int(round(x * (len(VIRIDIS) - 1)))]


def _nan(values):
    return [float("nan") if v is None else v for v in values]


def _span(values):
    vals = [v for v in values if v is not None and v == v]
    lo, hi = (min(vals), max(vals)) if vals else (0.0, 1.0)
    return (lo, hi) if hi > lo else (lo, lo + 1.0)


_MAIN = dict(left=15, top=9, width=62, height=72)
_CBAR = dict(left=80, top=9, width=3.2, height=72)


def build_project(op, data):
    """
    用 originpro（op）在当前 Origin 项目里建 EIS 拟合工作簿与图。
    仅依赖 Python 标准库与 originpro，可在 Origin 内置 Python 中直接运行。
    返回 dict(books=[...], graphs=[...], warnings=[...])。
    """
    spectra = data.get("spectra", [])
    param_columns = data.get("param_columns", [])
    param_rows = data.get("param_rows", [])
    trend = data.get("trend", {})
    made = dict(books=[], graphs=[], warnings=[])

    def lt(gp, layer_index, *cmds):
        for c in cmds:
            if not gp.obj.LT_execute(f"page.active={layer_index}; {c}"):
                made["warnings"].append(f"LabTalk 未执行：{c}")

    def place(gp, layer_index, box):
        lt(gp, layer_index, "layer.unit=1", *[f"layer.{k}={v}" for k, v in box.items()])

    def box_axes(gp, layer_index=1, remove_legend=True):
        cmds = [
            "layer.x.showAxes=3", "layer.y.showAxes=3",
            "layer.x2.ticks=0", "layer.y2.ticks=0",
            "layer.x.label.bold=0", "layer.y.label.bold=0",
        ]
        if remove_legend:
            cmds.append("label -r legend")
        lt(gp, layer_index, *cmds)

    def set_viridis(layer, plot, zmin, zmax, majors=8, minors=7):
        levels = [zmin + (zmax - zmin) * k / majors for k in range(majors + 1)]
        plot.zlevels = dict(minors=minors, levels=levels)
        idx, n = plot.index() + 1, majors * (minors + 1)
        for k in range(n):
            layer.obj.SetNumProp(f"plot{idx}.cmap.color{k + 1}", op.ocolor(viridis(k / (n - 1))))
        layer.obj.SetNumProp(f"plot{idx}.cmap.colorBelow", op.ocolor(VIRIDIS[0]))
        layer.obj.SetNumProp(f"plot{idx}.cmap.colorAbove", op.ocolor(VIRIDIS[-1]))
        layer.obj.DoMethod(f"plot{idx}.cmap.updateScale", "")

    aux = {}

    def aux_sheet(name):
        if "book" not in aux:
            wks = op.new_sheet("w", lname="EIS_fit_aux")
            wks.name = name
            aux["book"] = wks.get_book()
            made["books"].append("EIS_fit_aux")
            return wks
        return aux["book"].add_sheet(name, active=False)

    def add_colorbar(gp, name, vmin, vmax, title):
        try:
            m = 64
            ramp = [vmin + (vmax - vmin) * k / (m - 1) for k in range(m)]
            wc = aux_sheet(f"cb_{name}")
            wc.cols = 3
            wc.from_list(0, [float("nan")] + ramp, lname="value")
            wc.from_list(1, [0.0] + ramp)
            wc.from_list(2, [1.0] + ramp)
            layer = gp.add_layer(0)
            ok = gp.obj.LT_execute(
                f'plotvm irng:={wc.lt_range(False)}!1:0 format:=xacross rowpos:=selrow1 colpos:=selcol1 '
                f'ztitle:="{title}" type:=105 ogl:=[{gp.name}]2!')
            plots = layer.plot_list()
            if not ok or not plots:
                raise RuntimeError("plotvm 没有画出色标")
            set_viridis(layer, plots[0], vmin, vmax)
            layer.set_xlim(-0.5, 1.5)
            layer.set_ylim(vmin, vmax)
            place(gp, 2, _CBAR)
            lt(gp, 2, "layer.x.showAxes=3", "layer.y.showAxes=3", "layer.x.ticks=0", "layer.x2.ticks=0",
               "layer.y.ticks=0", "layer.y2.ticks=5", "layer.x.showLabels=0", "layer.y.showLabels=2",
               "layer.y2.label.bold=0", "label -r legend", "label -xb ;", "label -yl ;",
               f"label -yr {title}", "yr.show=1", "yr.rotate=90")
        except Exception as e:
            made["warnings"].append(f"{name} 的色标没有画成：{e}")

    # ---- 1. 工作簿：拟合参数
    wks_params = op.new_sheet("w", lname="拟合参数")
    wks_params.name = "params"
    book_params = wks_params.get_book()
    book_params.lname = "拟合参数"   # new_sheet 的 lname 走 LabTalk 命令行，中文会丢，这里再按对象属性设一次
    wks_params.cols = max(len(param_columns), 1)
    for col_i, col_def in enumerate(param_columns):
        key = col_def["key"]
        kind = col_def.get("kind", "num")
        raw_vals = [row.get(key) for row in param_rows]
        if kind == "str":
            vals = ["" if v is None else str(v) for v in raw_vals]
        else:
            vals = _nan(raw_vals)
        wks_params.from_list(
            col_i,
            vals,
            lname=col_def.get("lname", key),
            units=col_def.get("units", ""),
            comments=col_def.get("comments", ""),
        )
    made["books"].append("拟合参数")

    # ---- 2. 工作簿：拟合曲线（每条谱 5 列：f, Z', -Z'', Z'_fit, -Z''_fit）
    wks_curves = op.new_sheet("w", lname="拟合曲线")
    wks_curves.name = "curves"
    wks_curves.get_book().lname = "拟合曲线"
    wks_curves.cols = max(5 * len(spectra), 1)
    for i, s in enumerate(spectra):
        label = spectrum_label(s)
        base = 5 * i
        wks_curves.from_list(base + 0, _nan(s["freq"]), lname="f", units="Hz", comments=label)
        wks_curves.from_list(base + 1, _nan(s["z_re"]), lname="Z'", units="Ω", comments=label, axis="X")
        wks_curves.from_list(base + 2, _nan(s["neg_z_im"]), lname="-Z''", units="Ω", comments=label, axis="Y")
        wks_curves.from_list(base + 3, _nan(s["z_re_fit"]), lname="Z'_fit", units="Ω", comments=label, axis="X")
        wks_curves.from_list(base + 4, _nan(s["neg_z_im_fit"]), lname="-Z''_fit", units="Ω", comments=label, axis="Y")
    made["books"].append("拟合曲线")

    # ---- 3. 图：Nyquist_fit（实测散点 + 拟合线，viridis 按测量顺序着色）
    if spectra:
        gp_ny = op.new_graph(lname="Nyquist_fit", template="linesymb")
        gl_ny = gp_ny[0]
        order_vals = [float(s["index"]) for s in spectra]
        vmin, vmax = _span(order_vals)
        for i, v in enumerate(order_vals):
            color = viridis((v - vmin) / (vmax - vmin))
            base = 5 * i
            p_exp = gl_ny.add_plot(wks_curves, coly=base + 2, colx=base + 1, type="s")
            p_exp.color = color
            p_exp.set_cmd("-k 2", "-z 4")
            p_fit = gl_ny.add_plot(wks_curves, coly=base + 4, colx=base + 3, type="l")
            p_fit.color = color
            p_fit.set_cmd("-w 900")
        gl_ny.rescale()
        gl_ny.axis("x").title = "Z' / Ω"
        gl_ny.axis("y").title = "-Z'' / Ω"
        box_axes(gp_ny, remove_legend=True)
        place(gp_ny, 1, _MAIN)
        if len(spectra) > 1:
            add_colorbar(gp_ny, "Nyquist_fit", vmin, vmax, "Sequence #")
        made["graphs"].append("Nyquist_fit")

    # ---- 4. 图：参数趋势（有电位且 >= 2 条谱时生成，每个主要电阻一条线，charge / discharge 分开）
    trend_series = [s for s in trend.get("series", []) if len(s.get("x", [])) >= 1]
    if trend.get("has_voltage") and len(spectra) >= 2 and trend_series:
        wks_tr = book_params.add_sheet("trend", active=False)
        wks_tr.cols = 2 * len(trend_series)
        for i, ser in enumerate(trend_series):
            lbl = ser["label"]
            wks_tr.from_list(2 * i, _nan(ser["x"]), lname="E", units="V", comments=lbl, axis="X")
            wks_tr.from_list(2 * i + 1, _nan(ser["y"]), lname=lbl, units="Ω", axis="Y")

        gp_tr = op.new_graph(lname="参数趋势", template="linesymb")
        gp_tr.lname = "参数趋势"
        gl_tr = gp_tr[0]
        for i, ser in enumerate(trend_series):
            p = gl_tr.add_plot(wks_tr, coly=2 * i + 1, colx=2 * i, type="y")
            p.color = _TREND_COLORS[i % len(_TREND_COLORS)]
            sym = _GROUP_SYMBOLS.get(ser.get("group", ""), 2)
            p.set_cmd("-w 900", f"-k {sym}", "-z 6")
        gl_tr.rescale()
        gl_tr.axis("x").title = "E / V"
        gl_tr.axis("y").title = "R / Ω"
        box_axes(gp_tr, remove_legend=False)
        # 横轴刻度：按电位范围取 0.1 / 0.2 / 0.25 / 0.5 / 1 V 中最小且不超过 7 格的间隔，避免刻度文字挤在一起
        xs = [v for ser in trend_series for v in _nan(ser["x"]) if v == v]
        ys = [v for ser in trend_series for v in _nan(ser["y"]) if v == v]
        if xs:
            lo, hi = min(xs), max(xs)
            span = max(hi - lo, 1e-6)
            inc = next((c for c in (0.1, 0.2, 0.25, 0.5, 1.0, 2.0) if span / c <= 7), 5.0)
            x0, x1 = math.floor(lo / inc) * inc, math.ceil(hi / inc) * inc
            if x1 - x0 < inc:
                x0, x1 = x0 - inc, x1 + inc
            lt(gp_tr, 1, f"layer.x.from={x0:g}", f"layer.x.to={x1:g}", f"layer.x.inc={inc:g}")
        if ys and min(ys) >= 0:
            lt(gp_tr, 1, "layer.y.from=0")
        # 图例放在绘图区右侧：先定字号再 legend -r，图例框才会按文字宽度重算；页面不够宽时加宽页面
        place(gp_tr, 1, dict(left=12, top=9, width=60, height=74))
        lt(gp_tr, 1, "legend.fsize=14", "legend -r",
           "double need=(legend.width+250)/(1-0.74)", "if(page.width<need) page.width=need",
           "legend.left=page.width*0.74", "legend.top=page.height*0.09")
        made["graphs"].append("参数趋势")

    return made


def main():
    import json
    import originpro as op
    made = build_project(op, json.loads(DATA_JSON))
    print("ECSuite EIS Fit: %d workbooks, %d graphs created." % (len(made["books"]), len(made["graphs"])))
    for w in made["warnings"]:
        print("ECSuite warning:", w)
    return made


if DATA_JSON is not None:
    RESULT = main()
