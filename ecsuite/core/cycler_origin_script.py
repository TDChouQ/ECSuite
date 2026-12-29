# -*- coding: utf-8 -*-
r"""
ECSuite 生成的充放电分析 Origin 脚本：在 Origin 2021+ 里运行，得到整理好的数据表和图。

用法（需要 Origin 2021 及以上，不需要另外安装任何东西）：
    1. 打开 Origin，新建一个空项目
    2. 菜单 Window → Script Window，输入下面这一行后回车（路径换成本文件的实际位置）：
           run -pyf "D:\你的文件夹\origin\Cycler_Origin.py"
    3. 等几秒到几十秒，工作簿和图就建好了，自己另存为 .opju 即可

脚本只往当前项目里添加工作簿和图，不会新建、关闭或保存项目，也不会改动已有的内容。
"""
import math

# 导出时下面这一行会换成本次的分析结果
DATA_JSON = None  # @@DATA@@

PALETTE = ["#2F6FED", "#E64B35", "#00A087", "#B7791F", "#7E6148", "#8491B4", "#DC0000", "#4DBBD5"]
VIRIDIS = ['#440154', '#46075a', '#470d60', '#471365', '#48186a', '#481d6f', '#482374', '#482878', '#472d7b', '#46327e', '#453781', '#443b84', '#424086', '#404588', '#3e4989', '#3d4e8a', '#3a538b', '#38588c', '#365c8d', '#34608d', '#32648e', '#31688e', '#2f6c8e', '#2d708e', '#2c738e', '#2a778e', '#297b8e', '#277f8e', '#26828e', '#24868e', '#238a8d', '#218e8d', '#20928c', '#1f968b', '#1f9a8a', '#1f9e89', '#1fa187', '#21a585', '#23a983', '#26ad81', '#2ab07f', '#2fb47c', '#35b779', '#3bbb75', '#42be71', '#4ac16d', '#52c569', '#5ac864', '#65cb5e', '#6ece58', '#77d153', '#81d34d', '#8bd646', '#95d840', '#a0da39', '#aadc32', '#b5de2b', '#c0df25', '#cae11f', '#d5e21a', '#dfe318', '#eae51a', '#f4e61e', '#fde725']
NO_DATA = "#D9DCE1"


def viridis(x):
    x = 0.0 if x != x else min(1.0, max(0.0, x))
    return VIRIDIS[int(round(x * (len(VIRIDIS) - 1)))]


def _lt_text(t):
    """LabTalk 字符串里 % 会被当成替换符号（30%rate 会变成 30ate），换成全角；双引号换成单引号。"""
    return str(t).replace("%", "％").replace('"', "'")


def _nan(values):
    return [float("nan") if v is None else v for v in values]


def _cap_axis(prefix, units):
    """容量轴标题。画在一张图里的几个文件单位不一样（有的有质量、有的没有）时，不能只写第一个文件的单位。"""
    units = sorted(set(units))
    if len(units) == 1:
        return "%s (%s)" % (prefix, units[0].replace("mAh/g", "mAh g\\+(-1)"))
    return "%s (mAh g\\+(-1) or mAh, see worksheet)" % prefix


def build_project(op, data):
    """用 originpro（op）在当前项目里建工作簿和图。不依赖 numpy。返回 dict(books, graphs, warnings)。"""
    files = data.get("files", [])
    made = dict(books=[], graphs=[], warnings=[])

    def lt(gp, layer_index, *cmds):
        for c in cmds:
            if not gp.obj.LT_execute(f"page.active={layer_index}; {c}"):
                made["warnings"].append(f"LabTalk 未执行：{c}")

    def box_axes(gp, layer_index=1, legend=True):
        cmds = ["layer.x.showAxes=3", "layer.y.showAxes=3", "layer.x2.ticks=0", "layer.y2.ticks=0",
                "layer.x.label.bold=0", "layer.y.label.bold=0"]
        if not legend:
            cmds.append("label -r legend")
        lt(gp, layer_index, *cmds)

    MAIN = dict(left=16, top=8, width=62, height=74)

    def place(gp, layer_index, box=MAIN):
        lt(gp, layer_index, "layer.unit=1", *[f"layer.{k}={v}" for k, v in box.items()])

    def legend(gp, lines, where="right", box=MAIN, fsize=14):
        """自定义图例：lines 是 (图层号, 曲线号, 文字)；where = 'right'（图外右侧，页面不够宽时加宽）、
        'll'（图内左下）、'ur'（图内右上）。"""
        if not lines:
            lt(gp, 1, "label -r legend")
            return
        text = "%(CRLF)".join(f"\\l({l}.{p}) " + _lt_text(t) for l, p, t in lines)
        lt(gp, 1, f'legend.text$="{text}"', f"legend.fsize={fsize}")
        if where == "right":
            frac = (box["left"] + box["width"]) / 100 + 0.02
            lt(gp, 1, f"double need=(legend.width+250)/(1-{frac:g})", "if(page.width<need) page.width=need",
               f"legend.left=page.width*{frac:g}", f"legend.top=page.height*{box['top'] / 100:g}")
        elif where == "ll":
            lt(gp, 1, f"legend.left=page.width*{(box['left'] + 2) / 100:g}",
               f"legend.top=page.height*{(box['top'] + box['height'] - 2) / 100:g}-legend.height")
        else:
            lt(gp, 1, f"legend.left=page.width*{(box['left'] + box['width'] - 2) / 100:g}-legend.width",
               f"legend.top=page.height*{(box['top'] + 2) / 100:g}")

    def x_ticks(gp, values, layer_index=1):
        xs = [v for v in values if v is not None and v == v]
        if not xs:
            return
        lo, hi = min(xs), max(xs)
        span = max(hi - lo, 1e-6)
        inc = next((c for c in (0.05, 0.1, 0.2, 0.25, 0.5, 1.0, 2.0) if span / c <= 7), 5.0)
        x0, x1 = math.floor(lo / inc) * inc, math.ceil(hi / inc) * inc
        lt(gp, layer_index, f"layer.x.from={x0:g}", f"layer.x.to={x1:g}", f"layer.x.inc={inc:g}")

    def new_book(lname, first_sheet):
        wks = op.new_sheet("w", lname=lname)
        wks.name = first_sheet
        book = wks.get_book()
        book.lname = lname          # new_sheet 的 lname 走 LabTalk，中文会丢，按对象属性再设一次
        made["books"].append(lname)
        return book, wks

    def sheet_in(holder, name):
        if holder.get("book") is None:
            holder["book"], wks = new_book(holder["lname"], name)
            return wks
        return holder["book"].add_sheet(name, active=False)

    def new_graph(lname, template="linesymb"):
        gp = op.new_graph(lname=lname, template=template)
        gp.lname = lname
        made["graphs"].append(lname)
        return gp

    def short(f):
        return f"{f['index']}_{f['name'][:20]}"

    multi = len(files) > 1

    # ---- 1. 循环汇总 + 循环性能（左轴容量，右轴库仑效率）
    summ = {"lname": "循环汇总", "book": None}
    sheets = []
    for f in files:
        w = sheet_in(summ, f"S{f['index']}")
        w.cols = 7
        u = f["unit"]
        w.from_list(0, _nan(f["cycle"]), lname="圈数", axis="X", comments=f["name"])
        w.from_list(1, _nan(f["dchg"]), lname="放电容量", units=u, comments=f["name"])
        w.from_list(2, _nan(f["chg"]), lname="充电容量", units=u, comments=f["name"])
        w.from_list(3, _nan(f["ce"]), lname="库仑效率", units="%", comments=f["name"])
        w.from_list(4, _nan(f["retention"]), lname="容量保持率", units="%", comments=f["name"])
        w.from_list(5, f["rate"], lname="倍率")
        # 可逆容量：先放电时取充电容量，先充电时取放电容量
        w.from_list(6, _nan(f["rev"]), lname="可逆容量", units=u, comments=f["name"])
        sheets.append(w)
    if files:
        gp = new_graph("循环性能", template="doubley")
        g1, g2 = gp[0], gp[1]
        for i, (f, w) in enumerate(zip(files, sheets)):
            col = f.get("color") or PALETTE[i % len(PALETTE)]
            p = g1.add_plot(w, coly=1, colx=0, type="s")
            p.color = col
            p.set_cmd("-k 2", "-z 5")
            p = g1.add_plot(w, coly=2, colx=0, type="s")
            p.color = col
            p.set_cmd("-k 2", "-z 5", "-kf 1")
            p = g2.add_plot(w, coly=3, colx=0, type="s")
            p.color = col
            p.set_cmd("-k 3", "-z 4")
        g1.rescale(); g2.rescale()
        g1.axis("x").title = "Cycle number"
        g1.axis("y").title = _cap_axis("Capacity", [f["unit"] for f in files])
        if len({f["unit"] for f in files}) > 1:
            made["warnings"].append("循环性能图：各文件的容量单位不同（有的没有填质量），纵轴数值不能直接比较")
        place(gp, 1); place(gp, 2)
        lt(gp, 1, "layer.y.from=0", "layer.x.label.bold=0", "layer.y.label.bold=0", "layer.y.showAxes=1",
           "layer.x.showAxes=3", "layer.x2.ticks=0", "double ff=yl.font", "double fs=yl.fsize")
        lt(gp, 2, "layer.y.from=0", "layer.y.to=110", "layer.y.showAxes=2", "layer.y.showLabels=2",
           "layer.y2.ticks=5", "layer.y2.label.bold=0", 'label -yr "Coulombic efficiency (%)"', "yr.show=1",
           "yr.rotate=90", "yr.font=ff", "yr.fsize=fs")
        lines = []
        for i, f in enumerate(files):
            pre = f"{f['name']} " if multi else ""
            lines += [(1, 2 * i + 1, pre + "放电"), (1, 2 * i + 2, pre + "充电"), (2, i + 1, pre + "库仑效率")]
        legend(gp, lines, "ll", fsize=12)

    # ---- 2. 倍率性能
    rate_files = [(f, w) for f, w in zip(files, sheets) if f.get("is_rate")]
    if rate_files:
        gp = new_graph("倍率性能")
        gl = gp[0]
        for i, (f, w) in enumerate(rate_files):
            p = gl.add_plot(w, coly=6, colx=0, type="s")
            p.color = f.get("color") or PALETTE[i % len(PALETTE)]
            p.set_cmd("-k 2", "-z 6")
        gl.rescale()
        gl.axis("x").title = "Cycle number"
        gl.axis("y").title = _cap_axis("Reversible capacity", [f["unit"] for f, _ in rate_files])
        box_axes(gp)
        place(gp, 1)
        legend(gp, [(1, i + 1, f["name"]) for i, (f, _) in enumerate(rate_files)], "ll", fsize=12)
        ymax = max([v for f, _ in rate_files for v in f["rev"] if v is not None] or [1.0])
        lt(gp, 1, "layer.y.from=0", f"layer.y.to={ymax * 1.2:g}")
        for k, s in enumerate(rate_files[0][0]["segments"]):
            x = (s["start"] + s["end"]) / 2
            lt(gp, 1, f"label -a {x:g} {ymax * 1.1:g} -n rl{k} {_lt_text(s['label'])}", f"rl{k}.fsize=16")

    # ---- 3. 充放电曲线、dQ/dV
    def curve_book(lname, key, xk, yk, xname, xunit, yname, yunit, gtitle_x, gtitle_y):
        holder = {"lname": lname, "book": None}
        for f in files:
            items = f.get(key) or []
            if not items:
                continue
            w = sheet_in(holder, f"S{f['index']}")
            w.cols = 2 * len(items)
            for j, c in enumerate(items):
                w.from_list(2 * j, _nan(c[xk]), lname=xname, units=xunit if xunit else f["unit"],
                            comments=c["label"], axis="X")
                w.from_list(2 * j + 1, _nan(c[yk]), lname=yname, units=yunit, comments=c["label"], axis="Y")
            gp = new_graph(f"{lname}_{short(f)}", template="line")
            gl = gp[0]
            cycles = sorted({c["cycle"] for c in items})
            lo, hi = cycles[0], cycles[-1]
            for j, c in enumerate(items):
                p = gl.add_plot(w, coly=2 * j + 1, colx=2 * j, type="l")
                p.color = (f.get("color") or PALETTE[0]) if hi == lo else viridis(0.92 * (c["cycle"] - lo) / (hi - lo))
                p.set_cmd("-w 800")
            gl.rescale()
            gl.axis("x").title = gtitle_x if gtitle_x else "Capacity (%s)" % f["unit"].replace("mAh/g", "mAh g\\+(-1)")
            gl.axis("y").title = gtitle_y if gtitle_y != "dQ/dV" else (
                "dQ/dV (mAh g\\+(-1) V\\+(-1))" if f["unit"] == "mAh/g" else "dQ/dV (mAh V\\+(-1))")
            box_axes(gp)
            place(gp, 1)
            if xunit == "V":
                x_ticks(gp, [v for c in items for v in c[xk]])
            legend(gp, [(1, j + 1, c["label"]) for j, c in enumerate(items)], "right", fsize=12)

    curve_book("充放电曲线", "curves", "x", "y", "容量", "", "电压", "V", "", "Voltage (V)")
    curve_book("dQdV", "dqdv", "v", "d", "电压", "V", "dQ/dV", "", "Voltage (V)", "dQ/dV")

    # ---- 4. 峰位随圈数
    holder = {"lname": "峰位", "book": None}
    for f in files:
        pk = f.get("peaks") or {}
        if not pk.get("names") or not pk.get("cycles"):
            continue
        w = sheet_in(holder, f"S{f['index']}")
        w.cols = 1 + len(pk["names"])
        w.from_list(0, pk["cycles"], lname="圈数", axis="X")
        for j, (nm, pos) in enumerate(zip(pk["names"], pk["pos"])):
            w.from_list(j + 1, _nan(pos), lname=nm, units="V", axis="Y")
        gp = new_graph(f"峰位_{short(f)}")
        gl = gp[0]
        for j, kind in enumerate(pk["kinds"]):
            p = gl.add_plot(w, coly=j + 1, colx=0, type="s")
            p.color = PALETTE[j % len(PALETTE)]
            p.set_cmd("-k 2" if kind == "charge" else "-k 1", "-z 4")
        gl.rescale()
        gl.axis("x").title = "Cycle number"
        gl.axis("y").title = "Peak position (V)"
        box_axes(gp)
        place(gp, 1)
        legend(gp, [(1, j + 1, nm) for j, nm in enumerate(pk["names"])], "right", fsize=12)

    # ---- 5. dQ/dV 热图：横轴电压，纵轴圈数
    for f in files:
        for kind, h in (f.get("heat") or {}).items():
            name = f"热图_{short(f)}_{'充电' if kind == 'charge' else '放电'}"
            try:
                vmin, vmax = h["vmin"], h["vmax"]
                missing = vmin - (vmax - vmin) / 100
                wm = op.new_sheet("w", lname=name)
                wm.get_book().lname = name
                wm.name = "map"
                n = len(h["cycles"])
                wm.cols = n + 1
                wm.from_list(0, [float("nan")] + _nan(h["v"]), lname="V", units="V")
                for i, (c, row) in enumerate(zip(h["cycles"], h["z"]), 1):
                    vals = [missing if v is None else min(max(v, vmin), vmax) for v in row]
                    wm.from_list(i, [float(c)] + vals, lname=f"cycle {c}")
                made["books"].append(name)
                before = [p.name for p in op.pages("g")]
                ok = wm.get_book().obj.LT_execute(
                    f'plotvm irng:={wm.lt_range(False)}!1:0 format:=yacross rowpos:=selrow1 colpos:=selcol1 '
                    f'ztitle:="|dQ/dV|" type:=105 ogl:=<new template:=heatmap>')
                new = [p for p in op.pages("g") if p.name not in before]
                if not ok or not new:
                    raise RuntimeError("plotvm 没有画出热图")
                gp = new[0]
                gp.lname = name
                gl = gp[0]
                plot = gl.plot_list()[0]
                majors, minors = 8, 7
                plot.zlevels = dict(minors=minors, levels=[vmin + (vmax - vmin) * k / majors for k in range(majors + 1)])
                idx, m = plot.index() + 1, majors * (minors + 1)
                for k in range(m):
                    gl.obj.SetNumProp(f"plot{idx}.cmap.color{k + 1}", op.ocolor(viridis(k / (m - 1))))
                gl.obj.SetNumProp(f"plot{idx}.cmap.colorBelow", op.ocolor(NO_DATA))
                gl.obj.SetNumProp(f"plot{idx}.cmap.colorAbove", op.ocolor(VIRIDIS[-1]))
                gl.obj.DoMethod(f"plot{idx}.cmap.updateScale", "")
                gl.axis("x").title = "Voltage (V)"
                gl.axis("y").title = "Cycle number"
                lt(gp, 1, "layer.x.label.bold=0", "layer.y.label.bold=0")
                made["graphs"].append(name)
            except Exception as e:
                made["warnings"].append(f"{name} 没有画成：{e}")

    # ---- 6. GITT：log D – Es
    holder = {"lname": "GITT", "book": None}
    for f in files:
        g = f.get("gitt")
        if not g:
            continue
        w = sheet_in(holder, f"S{f['index']}")
        kinds = [k for k in ("放电", "充电") if k in g["kind"]]
        w.cols = 4 * len(kinds)
        for j, k in enumerate(kinds):
            ix = [i for i, kk in enumerate(g["kind"]) if kk == k]
            w.from_list(4 * j, _nan([g["es"][i] for i in ix]), lname="Es", units="V", comments=k, axis="X")
            w.from_list(4 * j + 1, _nan([g["logd"][i] for i in ix]), lname="log D", units="cm2/s", comments=k, axis="Y")
            w.from_list(4 * j + 2, _nan([g["cap"][i] for i in ix]), lname="比容量", units="mAh/g", comments=k)
            w.from_list(4 * j + 3, _nan([g["r"][i] for i in ix]), lname="欧姆内阻", units="Ω", comments=k)
        if all(v is None for v in g["logd"]):
            made["warnings"].append(f"{f['name']}：没有扩散系数（导出前没有填写电极参数），只建了数据表")
            continue
        gp = new_graph(f"GITT_{short(f)}")
        gl = gp[0]
        for j, k in enumerate(kinds):
            p = gl.add_plot(w, coly=4 * j + 1, colx=4 * j, type="y")
            p.color = f.get("color") or PALETTE[j]              # 充电、放电用实心 / 空心区分
            p.set_cmd("-k 1" if k == "放电" else "-k 2", "-z 6", "-w 600", "-kf 0" if k == "放电" else "-kf 1")
        gl.rescale()
        gl.axis("x").title = "Voltage (V)"
        gl.axis("y").title = "log\\-(10) D (cm\\+(2) s\\+(-1))"
        box_axes(gp)
        place(gp, 1)
        x_ticks(gp, g["es"])
        legend(gp, [(1, j + 1, k) for j, k in enumerate(kinds)], "right", fsize=12)
    return made


def main():
    import json
    import originpro as op
    made = build_project(op, json.loads(DATA_JSON))
    print("ECSuite Cycler: %d workbooks, %d graphs created." % (len(made["books"]), len(made["graphs"])))
    for w in made["warnings"]:
        print("ECSuite warning:", w)
    return made


if DATA_JSON is not None:
    RESULT = main()
