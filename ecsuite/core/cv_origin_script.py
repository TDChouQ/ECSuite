# -*- coding: utf-8 -*-
r"""
ECSuite 生成的不同扫速 CV Origin 脚本：在 Origin 2021+ 里运行，得到整理好的数据表、CV 叠加图和热图。

用法（需要 Origin 2021 及以上，不需要另外安装任何东西）：
    1. 打开 Origin，新建一个空项目
    2. 菜单 Window → Script Window，输入下面这一行后回车（路径换成本文件的实际位置）：
           run -pyf "D:\你的文件夹\origin\CV_Origin.py"
    3. 等几秒到几十秒，工作簿和图就建好了，自己另存为 .opju 即可

热图上半是还原（电位降低），下半是氧化（电位升高），每一半的扫速都从下往上增大；刻度之间是线性插值。
脚本只往当前项目里添加工作簿和图，不会新建、关闭或保存项目，也不会改动已有的内容。
"""
# 导出时下面这一行会换成本次的数据
DATA_JSON = None  # @@DATA@@


def build_project(op, data):
    """用 originpro（op）在当前项目里建工作簿和图。不依赖 numpy。返回 dict(books, graphs, warnings)。"""
    made = dict(books=[], graphs=[], warnings=[])
    rates, curves, vmax = data["rates"], data["curves"], data["vmax"]

    def lt(gp, *cmds):
        for c in cmds:
            if not gp.obj.LT_execute(f"page.active=1; {c}"):
                made["warnings"].append(f"LabTalk 未执行：{c}")

    def frame(gp, *cmds):
        lt(gp, "layer.x.showAxes=3", "layer.y.showAxes=3", "layer.x2.ticks=0", "layer.y2.ticks=0",
           "layer.x.label.bold=0", "layer.y.label.bold=0", *cmds)

    def nice_step(lo, hi):
        """电位轴的主刻度间隔：总共不超过 7 个。"""
        return next((c for c in (0.05, 0.1, 0.2, 0.25, 0.5, 1.0) if (hi - lo) / c <= 7), 2.0)

    def color_at(table, x):
        return table[int(round(min(1.0, max(0.0, x)) * (len(table) - 1)))]

    # ---- 1. 选中的各圈 CV
    w = op.new_sheet("w", lname="CV_curves")
    w.name = "curves"
    w.cols = 2 * len(curves)
    for k, c in enumerate(curves):
        w.from_list(2 * k, c["e"], lname="E", units="V", comments=c["label"], axis="X")
        w.from_list(2 * k + 1, c["i"], lname="I", units="mA", comments=c["label"], axis="Y")
    made["books"].append("CV_curves")
    gp = op.new_graph(lname="CV_curves", template="line")
    gl = gp[0]
    span = (rates[-1] - rates[0]) or 1.0
    for k, c in enumerate(curves):
        p = gl.add_plot(w, coly=2 * k + 1, colx=2 * k, type="l")
        p.color = color_at(data["rainbow"], 0.1 + 0.8 * (c["rate"] - rates[0]) / span)      # 两端太暗，不用
        p.set_cmd("-w 900")
    gl.rescale()
    lo, hi = min(min(c["e"]) for c in curves), max(max(c["e"]) for c in curves)
    gl.set_xlim(lo - 0.03 * (hi - lo), hi + 0.03 * (hi - lo), nice_step(lo, hi))
    gl.axis("x").title = "Potential (V)"
    gl.axis("y").title = "Current (mA)"
    frame(gp, 'legend.text$="' + "%(CRLF)".join(f"\\l({k + 1}) {c['label']}" for k, c in enumerate(curves)) + '"',
          "legend.fsize=14", "legend.showframe=0",
          "legend.x=layer.x.to-legend.dx/2-0.02*(layer.x.to-layer.x.from)",
          "legend.y=layer.y.to-legend.dy/2-0.02*(layer.y.to-layer.y.from)")
    made["graphs"].append("CV_curves")

    # ---- 2. 纵轴刻度的文字：热图每行一个，只有实测扫速所在的行有字
    wt = op.new_sheet("w", lname="CV_map_ticks")
    wt.name = "ticks"
    wt.cols = 1
    labels = dict((int(t[0]), t[1]) for t in data["ticks"])
    wt.from_list(0, [labels.get(k) or " " for k in range(len(data["pos"]) + 1)], lname="scan rate", units="mV/s")
    made["books"].append("CV_map_ticks")
    tick_txt = f"{wt.get_book().name}_A"

    # ---- 3. 热图
    def cv_map(name, rows, table, vmin, ztitle, text_color):
        missing = vmin - (vmax - vmin) / 100          # 上下两半之间的留白，低于色标下限，显示为白色
        wm = op.new_sheet("w", lname=name)
        wm.name = "map"
        wm.cols = len(rows) + 1
        wm.from_list(0, [float("nan")] + data["e"], lname="E", units="V")
        for k, (pos, row) in enumerate(zip(data["pos"], rows), 1):
            wm.from_list(k, [pos] + [missing if v is None else min(max(v, vmin), vmax) for v in row])
        # 顶端多补一行一样的数据：Origin 只给离上限满一格的刻度写字，不补的话最高扫速的字出不来
        wm.cols = len(rows) + 2
        wm.from_list(len(rows) + 1, [len(rows)] + [min(max(v, vmin), vmax) for v in rows[-1]])
        made["books"].append(name)
        before = [p.name for p in op.pages("g")]
        ok = wm.get_book().obj.LT_execute(
            f'plotvm irng:={wm.lt_range(False)}!1:0 format:=yacross rowpos:=selrow1 colpos:=selcol1 '
            f'ztitle:="{ztitle}" type:=105 ogl:=<new template:=heatmap>')
        new = [p for p in op.pages("g") if p.name not in before]
        if not ok or not new:
            raise RuntimeError("plotvm 没有画出热图")
        gp = new[0]
        gp.lname = name
        gl = gp[0]
        plot = gl.plot_list()[0]
        majors, minors = 8, 7
        plot.zlevels = dict(minors=minors, levels=[vmin + (vmax - vmin) * k / majors for k in range(majors + 1)])
        idx, n = plot.index() + 1, majors * (minors + 1)
        for k in range(n):
            gl.obj.SetNumProp(f"plot{idx}.cmap.color{k + 1}", op.ocolor(color_at(table, k / (n - 1))))
        gl.obj.SetNumProp(f"plot{idx}.cmap.colorBelow", op.ocolor("#FFFFFF"))
        gl.obj.SetNumProp(f"plot{idx}.cmap.colorAbove", op.ocolor(table[-1]))
        gl.obj.DoMethod(f"plot{idx}.cmap.updateScale", "")
        x0, x1 = data["e"][0], data["e"][-1]
        gl.set_xlim(x0, x1, nice_step(x0, x1))
        gl.set_ylim(-0.5, len(rows) + 0.05, 1)
        gl.axis("x").title = "Potential (V)"
        gl.axis("y").title = "Scan rate (mV s\\+(-1))"
        frame(gp, "layer.y.inc=1", "layer.y.ticks=0", "layer.y.label.type=2", f"layer.y.label.dataset$={tick_txt}",
              "layer.y.label.pt=16")
        for k, t in enumerate(data["ticks"], 1):       # 实测扫速的短刻度线，画在轴的外侧
            lt(gp, f"draw -n tk{k} -l {{{x0 - 0.015 * (x1 - x0):g},{t[0]},{x0:g},{t[0]}}}", f"tk{k}.lineWidth=1.5")
        x = x1 - 0.02 * (x1 - x0)
        for key, text, y in (("red", "Reduction", len(rows) - 5), ("oxi", "Oxidation", 6)):
            lt(gp, f"label -a {x:g} {y:g} -n {key} {text}", f"{key}.fsize=18", f"{key}.color=color({text_color})",
               f"{key}.x={x:g}-{key}.dx/2")
        made["graphs"].append(name)

    for args in (("CV_map", data["signed"], data["rdbu"], -vmax, "I (mA)", "black"),
                 ("CV_map_rainbow", data["strength"], data["rainbow"], 0.0, "|I| (mA)", "white")):
        try:
            cv_map(*args)
        except Exception as e:
            made["warnings"].append(f"{args[0]} 没有画成：{e}")
    return made


def main():
    import json
    import originpro as op
    made = build_project(op, json.loads(DATA_JSON))
    print("ECSuite CV: %d workbooks, %d graphs created." % (len(made["books"]), len(made["graphs"])))
    for w in made["warnings"]:
        print("ECSuite warning:", w)
    return made


if DATA_JSON is not None:
    RESULT = main()
