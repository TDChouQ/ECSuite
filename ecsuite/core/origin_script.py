# -*- coding: utf-8 -*-
r"""
ECSuite 生成的 Origin 脚本：在 Origin 里运行，得到整理好的 DRT 数据表和画好的图。

用法（需要 Origin 2021 及以上，不需要另外安装任何东西）：
    1. 打开 Origin，新建一个空项目
    2. 菜单 Window → Script Window，输入下面这一行后回车（路径换成本文件的实际位置）：
           run -pyf "D:\你的文件夹\DRT_Origin.py"
    3. 等几秒到十几秒，工作簿和图就建好了，自己另存为 .opju 即可

脚本只往当前项目里添加工作簿和图，不会新建、关闭或保存项目，也不会改动已有的内容。

建好的内容（图的样式与 summary 文件夹里的 PNG 一致：viridis 配色 + 右侧色标）：
    工作簿 DRT        工作表 all / initial / charge / discharge：第一列 tau，其余每列一条谱的 gamma
    工作簿 Nyquist    每条谱两列：Z'、-Z''
    图 DRT_all、DRT_<分组>      gamma – tau 叠加图（横轴对数；全部谱按测量顺序着色，分组按电位着色）
    图 DRT_map、DRT_map_log    二维图：横轴 tau，纵轴测量顺序（标电位），颜色 gamma（线性 / 对数色标）
    图 Nyquist                 -Z'' – Z' 叠加图
    工作簿 DRT_map、DRT_map_log、DRT_aux 是画二维图和色标用的辅助数据（二维图的数据在色标下限处截断，
    没有数据的格子填了一个低于下限的数），分析请用工作簿 DRT 里的原始数值。
"""
# 导出时下面这一行会换成本次的 DRT 结果
DATA_JSON = None  # @@DATA@@


def spectrum_label(s):
    v = "" if s["voltage"] is None else f" {s['voltage']:.4f}V"
    g = f" {s['group']}" if s["group"] else ""
    return f"#{s['index']}{g}{v}"


# matplotlib 的 viridis 色表（64 级），让 Origin 里的配色与程序自己出的 PNG 一致
VIRIDIS = ['#440154', '#46075a', '#470d60', '#471365', '#48186a', '#481d6f', '#482374', '#482878', '#472d7b', '#46327e', '#453781', '#443b84', '#424086', '#404588', '#3e4989', '#3d4e8a', '#3a538b', '#38588c', '#365c8d', '#34608d', '#32648e', '#31688e', '#2f6c8e', '#2d708e', '#2c738e', '#2a778e', '#297b8e', '#277f8e', '#26828e', '#24868e', '#238a8d', '#218e8d', '#20928c', '#1f968b', '#1f9a8a', '#1f9e89', '#1fa187', '#21a585', '#23a983', '#26ad81', '#2ab07f', '#2fb47c', '#35b779', '#3bbb75', '#42be71', '#4ac16d', '#52c569', '#5ac864', '#65cb5e', '#6ece58', '#77d153', '#81d34d', '#8bd646', '#95d840', '#a0da39', '#aadc32', '#b5de2b', '#c0df25', '#cae11f', '#d5e21a', '#dfe318', '#eae51a', '#f4e61e', '#fde725']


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


# 主图层和色标图层在页面上的位置（占页面的百分比）
_MAIN = dict(left=15, top=9, width=62, height=72)
_CBAR = dict(left=80, top=9, width=3.2, height=72)


def build_project(op, data):
    """
    用 originpro（op）在当前 Origin 项目里建工作簿和图，图的样式尽量与程序输出的 PNG 一致：
    viridis 配色（按电位 / 测量顺序着色）、右侧色标、对数横轴、方框坐标轴，以及 DRT 二维图。
    既可以由外部 Python 驱动，也可以在 Origin 自带的 Python 里直接调用（不依赖 numpy）。
    返回 dict(books=[...], graphs=[...], warnings=[...])。
    """
    import math
    tau, spectra = _nan(data["tau"]), data["spectra"]
    groups = [g for g in dict.fromkeys(s["group"] for s in spectra) if g]
    made = dict(books=[], graphs=[], warnings=[])
    finite_tau = [t for t in tau if t == t and t > 0]

    def lt(gp, layer_index, *cmds):
        """在指定图层上执行 LabTalk（先把该图层设为当前图层）。"""
        for c in cmds:
            if not gp.obj.LT_execute(f"page.active={layer_index}; {c}"):
                made["warnings"].append(f"LabTalk 未执行：{c}")

    def place(gp, layer_index, box):
        lt(gp, layer_index, "layer.unit=1", *[f"layer.{k}={v}" for k, v in box.items()])

    def box_axes(gp, layer_index=1):
        """方框坐标轴（上、右只画轴线不画刻度），刻度标签不加粗。"""
        lt(gp, layer_index, "layer.x.showAxes=3", "layer.y.showAxes=3", "layer.x2.ticks=0", "layer.y2.ticks=0",
           "layer.x.label.bold=0", "layer.y.label.bold=0", "label -r legend")

    def set_viridis(layer, plot, zmin, zmax, log=False, majors=8, minors=7, below=VIRIDIS[0]):
        """把颜色映射设成 viridis：majors 个主级别（色标上标数字），每个主级别再分 minors+1 个颜色。"""
        if log:
            levels = [zmin * (zmax / zmin) ** (k / majors) for k in range(majors + 1)]
        else:
            levels = [zmin + (zmax - zmin) * k / majors for k in range(majors + 1)]
        plot.zlevels = dict(minors=minors, levels=levels)
        idx, n = plot.index() + 1, majors * (minors + 1)
        for k in range(n):
            layer.obj.SetNumProp(f"plot{idx}.cmap.color{k + 1}", op.ocolor(viridis(k / (n - 1))))
        layer.obj.SetNumProp(f"plot{idx}.cmap.colorBelow", op.ocolor(below))
        layer.obj.SetNumProp(f"plot{idx}.cmap.colorAbove", op.ocolor(VIRIDIS[-1]))
        layer.obj.DoMethod(f"plot{idx}.cmap.updateScale", "")

    aux = {}

    def aux_sheet(name):
        """辅助数据（色标渐变、刻度标签）统一放在工作簿 DRT_aux 里。"""
        if "book" not in aux:
            wks = op.new_sheet("w", lname="DRT_aux")
            wks.name = name
            aux["book"] = wks.get_book()
            made["books"].append("DRT_aux")
            return wks
        return aux["book"].add_sheet(name, active=False)

    def add_colorbar(gp, name, vmin, vmax, title):
        """在图的右侧加一个色标：第二个图层里画一条 viridis 渐变，右轴标数值。"""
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

    def log_tau_axis(gp, gl):
        gl.xscale = "log10"
        if finite_tau:
            gl.set_xlim(min(finite_tau), max(finite_tau))
        lt(gp, 1, "layer.x.label.numFormat=2")          # 刻度标签写成 10 的幂

    # ---- 工作簿 DRT
    def fill_sheet(wks, items):
        wks.cols = len(items) + 1
        wks.from_list(0, tau, lname="tau", units="s", axis="X")
        for i, s in enumerate(items, 1):
            # 不写 Comments：Origin 的图例优先显示 Comments，留空才会显示长名称（序号 + 分组 + 电位）
            wks.from_list(i, _nan(s["gamma"]), lname=spectrum_label(s), units="Ω", axis="Y")

    def color_values(items, by_voltage):
        """每条谱用来着色的数值：分组图按电位，全部谱按测量顺序（与 PNG 汇总图一致）。"""
        if by_voltage and all(s["voltage"] is not None for s in items):
            return [s["voltage"] for s in items], "E / V"
        return [float(s["index"]) for s in items], "Sequence #"

    def drt_graph(wks, items, name, by_voltage):
        gp = op.new_graph(lname=name, template="line")
        gl = gp[0]
        values, title = color_values(items, by_voltage)
        vmin, vmax = _span(values)
        for i, v in enumerate(values, 1):
            plot = gl.add_plot(wks, coly=i, colx=0, type="l")
            plot.color = viridis((v - vmin) / (vmax - vmin))
            plot.set_cmd("-w 900")                      # 线宽 1.8 pt
        gl.rescale()
        log_tau_axis(gp, gl)
        gmax = max([g for s in items for g in s["gamma"] if g is not None] or [1.0])
        if gmax > 0:
            gl.set_ylim(0, 1.1 * gmax)
        gl.axis("x").title = "τ / s"
        gl.axis("y").title = "γ(τ) / Ω"
        box_axes(gp)
        place(gp, 1, _MAIN)
        if len(items) > 1:
            add_colorbar(gp, name, vmin, vmax, title)
        made["graphs"].append(name)
        return gp

    wks_all = op.new_sheet("w", lname="DRT")
    wks_all.name = "all"
    book = wks_all.get_book()
    fill_sheet(wks_all, spectra)
    made["books"].append("DRT")
    sheets = [("all", wks_all, spectra)]
    for g in groups:
        items = [s for s in spectra if s["group"] == g]
        wks = book.add_sheet(g, active=False)
        fill_sheet(wks, items)
        sheets.append((g, wks, items))

    # ---- 工作簿 Nyquist：每条谱 Z'(X)、-Z''(Y)
    wks_ny = op.new_sheet("w", lname="Nyquist")
    wks_ny.name = "Nyquist"
    wks_ny.cols = 2 * len(spectra)
    for i, s in enumerate(spectra):
        label = spectrum_label(s)
        wks_ny.from_list(2 * i, _nan(s["z_re"]), lname="Z'", units="Ω", comments=label, axis="X")
        wks_ny.from_list(2 * i + 1, [float("nan") if v is None else -v for v in s["z_im"]],
                         lname="-Z''", units="Ω", comments=label, axis="Y")
    made["books"].append("Nyquist")

    # ---- DRT 叠加图：全部谱按测量顺序着色，各分组按电位着色
    for name, wks, items in sheets:
        if items:
            drt_graph(wks, items, f"DRT_{name}", by_voltage=(name != "all"))

    # ---- DRT 二维图：横轴 tau（对数），纵轴测量顺序（标电位），颜色 gamma；线性、对数色标各一张
    NO_DATA = "#D9DCE1"          # 某条谱的频率范围之外（没有数据）显示为灰色，与 PNG 一致

    def drt_map(name, log):
        n = len(spectra)
        keep = [j for j, t in enumerate(tau) if t == t and t > 0][::2]      # tau 每两点取一点，够用且更快
        gmax = max([v for s in spectra for v in s["gamma"] if v is not None] or [1.0])
        zmin = gmax * 1e-3 if log else 0.0
        missing = zmin / 10 if log else -gmax / 100
        # 画图用的数据：真实值不低于色标下限，没有数据的格子填一个低于下限的数（显示为灰色）
        wm = op.new_sheet("w", lname=name)
        wm.name = "map"
        wm.cols = n + 1
        wm.from_list(0, [float("nan")] + [tau[j] for j in keep], lname="tau", units="s",
                     comments=f"plot data: values clipped at {zmin:g}; {missing:g} = no data")
        for i, s in enumerate(spectra, 1):
            col = [missing if s["gamma"][j] is None else max(zmin, s["gamma"][j]) for j in keep]
            wm.from_list(i, [float(i)] + col, lname=spectrum_label(s))
        made["books"].append(name)
        before = [p.name for p in op.pages("g")]
        ok = wm.get_book().obj.LT_execute(
            f'plotvm irng:={wm.lt_range(False)}!1:0 format:=yacross rowpos:=selrow1 colpos:=selcol1 '
            f'ztitle:="γ(τ) / Ω" type:=105 ogl:=<new template:=heatmap>')
        new = [p for p in op.pages("g") if p.name not in before]
        if not ok or not new:
            raise RuntimeError("plotvm 没有画出二维图")
        gp = new[0]
        gp.lname = name
        gl = gp[0]
        if log:
            set_viridis(gl, gl.plot_list()[0], zmin, gmax, log=True, majors=6, minors=9, below=NO_DATA)
        else:
            set_viridis(gl, gl.plot_list()[0], 0.0, gmax, below=NO_DATA)
        log_tau_axis(gp, gl)
        step = max(1, math.ceil(n / 24))
        gl.set_ylim(n + 0.5, 0.5, step)                                  # 第一条谱在最上面
        lt(gp, 1, f"layer.y.inc={step}")
        gl.axis("x").title = "τ / s"
        gl.axis("y").title = "E (measurement order)"
        # 纵轴刻度标签换成电位
        wt = aux_sheet(f"ticks_{name}")
        wt.cols = 1
        wt.from_list(0, [f"{s['voltage']:.3f} V" if s["voltage"] is not None else f"#{s['index']}"
                         for s in spectra], lname="label")
        nsheet = len(list(aux["book"]))
        dataset = f"{aux['book'].name}_A" + ("" if nsheet == 1 else f"@{nsheet}")
        lt(gp, 1, "layer.y.label.type=2", f"layer.y.label.dataset$={dataset}",
           "layer.x.label.bold=0", "layer.y.label.bold=0")
        # 分组边界（白色虚线）和分组名
        x0, x1 = (min(finite_tau), max(finite_tau)) if finite_tau else (1e-6, 1.0)
        prev, k = None, 0
        for i, s in enumerate(spectra, 1):
            if s["group"] != prev:
                k += 1
                if prev is not None:
                    lt(gp, 1, f"draw -n gb{k} -l {{{x0:g},{i - 0.5},{x1:g},{i - 0.5}}}",
                       f"gb{k}.color=color(white)", f"gb{k}.linetype=2")
                if s["group"]:
                    lt(gp, 1, f"label -a {x0 * 1.6:g} {i - 0.4} -n gt{k} {s['group']}",
                       f"gt{k}.color=color(white)", f"gt{k}.fsize=14")
                prev = s["group"]
        made["graphs"].append(name)

    if len(spectra) >= 2:
        for name, log in (("DRT_map", False), ("DRT_map_log", True)):
            try:
                drt_map(name, log)
            except Exception as e:
                made["warnings"].append(f"{name} 没有画成：{e}")

    # ---- Nyquist 叠加图：按测量顺序着色
    gp = op.new_graph(lname="Nyquist", template="linesymb")
    gl = gp[0]
    values = [float(s["index"]) for s in spectra]
    vmin, vmax = _span(values)
    for i, v in enumerate(values):
        plot = gl.add_plot(wks_ny, coly=2 * i + 1, colx=2 * i, type="y")
        plot.color = viridis((v - vmin) / (vmax - vmin))
        plot.set_cmd("-w 600", "-k 2", "-z 4")              # 线宽 1.2 pt，实心圆点，点大小 4
    gl.rescale()
    gl.axis("x").title = "Z' / Ω"
    gl.axis("y").title = "-Z'' / Ω"
    box_axes(gp)
    place(gp, 1, _MAIN)
    if len(spectra) > 1:
        add_colorbar(gp, "Nyquist", vmin, vmax, "Sequence #")
    made["graphs"].append("Nyquist")
    return made


def main():
    import json
    import originpro as op
    made = build_project(op, json.loads(DATA_JSON))
    print("ECSuite: %d workbooks, %d graphs created." % (len(made["books"]), len(made["graphs"])))
    for w in made["warnings"]:
        print("ECSuite warning:", w)
    return made


if DATA_JSON is not None:        # 带着数据（即导出后的脚本）在 Origin 里运行时才执行；被程序导入时不执行
    RESULT = main()
