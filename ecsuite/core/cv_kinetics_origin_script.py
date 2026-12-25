# -*- coding: utf-8 -*-
r"""
ECSuite 生成的 CV 动力学 Origin 脚本：在 Origin 2021+ 里运行，得到 b 值、峰电流 – v^1/2、电容电流和电容贡献四张图。

用法（需要 Origin 2021 及以上，不需要另外安装任何东西）：
    1. 打开 Origin，新建一个空项目
    2. 菜单 Window → Script Window，输入下面这一行后回车（路径换成本文件的实际位置）：
           run -pyf "D:\你的文件夹\origin\CV_Kinetics_Origin.py"
    3. 等几秒，工作簿和图就建好了，自己另存为 .opju 即可

脚本只往当前项目里添加工作簿和图，不会新建、关闭或保存项目，也不会改动已有的内容。
"""
# 导出时下面这一行会换成本次的数据
DATA_JSON = None  # @@DATA@@


def build_project(op, data):
    """用 originpro（op）在当前项目里建工作簿和图。不依赖 numpy。返回 dict(books, graphs, warnings)。"""
    from math import log10
    made = dict(books=[], graphs=[], warnings=[])
    red, blue = "#C0392B", "#2E75B6"
    kinds = (("anodic", "Oxidation", red), ("cathodic", "Reduction", blue))

    def lt(gp, *cmds):
        for c in cmds:
            if not gp.obj.LT_execute(f"page.active=1; {c}"):
                made["warnings"].append(f"LabTalk 未执行：{c}")

    def book(name, cols):
        w = op.new_sheet("w", lname=name)
        w.name = "data"
        w.cols = len(cols)
        for k, (vals, lname, units, axis) in enumerate(cols):
            w.from_list(k, vals, lname=lname, units=units, axis=axis)
        made["books"].append(name)
        return w

    def graph(name, xt, yt, template="scatter"):
        gp = op.new_graph(lname=name, template=template)
        gl = gp[0]
        gl.axis("x").title, gl.axis("y").title = xt, yt
        made["graphs"].append(name)
        return gp, gl

    def finish(gp, legend, *cmds):
        lt(gp, "layer.x.showAxes=3", "layer.y.showAxes=3", "layer.x2.ticks=0", "layer.y2.ticks=0",
           "layer.x.label.bold=0", "layer.y.label.bold=0", *cmds,
           'legend.text$="' + "%(CRLF)".join(legend) + '"', "legend.fsize=16", "legend.showframe=0")

    def corner(gp, left):
        side = "layer.x.from+legend.dx/2+0.03" if left else "layer.x.to-legend.dx/2-0.03"
        lt(gp, f"legend.x={side}*(layer.x.to-layer.x.from)", "legend.y=layer.y.to-legend.dy/2-0.03*(layer.y.to-layer.y.from)")

    def pad(vals, frac=0.08):
        d = (max(vals) - min(vals)) or 1.0
        return min(vals) - frac * d, max(vals) + frac * d

    # ---- 1、2. b 值和峰电流 – v^1/2
    got = [(k, name, color, data["peaks"][k]) for k, name, color in kinds if data["peaks"].get(k)]
    if got:
        cols, cols2 = [], []
        for _k, name, _c, p in got:
            x = [log10(v) for v in p["rate"]]
            y = [log10(abs(v)) for v in p["raw"]]
            cols += [(x, "lg v", "mV/s", "X"), (y, f"lg |ip| {name}", "mA", "Y"),
                     ([p["b"] * v + p["a"] for v in x], f"fit {name}", "", "Y")]
            s = [v ** 0.5 for v in p["rate"]]
            cols2 += [(s, "v^1/2", "(mV/s)^1/2", "X"), (p["net"], f"ip {name}, baseline-corrected", "mA", "Y")]
        for name, w, step in (("CV_b_value", book("CV_b_value", cols), 3), ("CV_ip_sqrt_v", book("CV_ip_sqrt_v", cols2), 2)):
            first = step == 3
            gp, gl = graph(name, "lg v (mV s\\+(-1))" if first else "v\\+(1/2) (mV s\\+(-1))\\+(1/2)",
                           "lg |i\\-(p)| (mA)" if first else "i\\-(p) (mA)")
            legend, n = [], 0
            src = cols if first else cols2
            for k, (_k, label, color, p) in enumerate(got):
                if first:                       # 先画拟合线再画点：Origin 会把最后加的一条自动补进图例
                    q = gl.add_plot(w, coly=step * k + 2, colx=step * k, type="l")
                    q.color = color
                    q.set_cmd("-w 1000")
                    n += 1
                q = gl.add_plot(w, coly=step * k + 1, colx=step * k, type="s")
                q.color, q.symbol_size, q.symbol_kind = color, 11, 2
                n += 1
                legend.append(f"\\l({n}) {label}" + (f"  b = {p['b']:.2f}" if first else ""))
            xs = [v for c in src[::step] for v in c[0]]
            ys = [v for k, c in enumerate(src) if k % step for v in c[0]]
            gl.set_xlim(*pad(xs))
            lo, hi = pad(ys)
            gl.set_ylim(lo, hi + 0.18 * (hi - lo))
            finish(gp, legend)
            corner(gp, True)

    # ---- 3. 电容电流（最高扫速），闭合曲线内填色。首尾要接上，否则 Origin 会一直填到底边；
    # 填色的点太多（约 700 个以上）时 Origin 会断开，所以电容电流隔一个点取一个
    e = data["e"]
    cols = []
    closed = lambda up, down: up + down[::-1] + up[:1]
    thin = lambda v: v[:-1:2] + v[-1:]
    loop_e, thin_e = closed(e, e), closed(thin(e), thin(e))
    for c in data["curves"]:
        tag = f"{c['rate']:g} mV/s"
        cols += [(loop_e, "E", "V", "X"), (closed(c["ox"], c["red"]), f"Total {tag}", "mA", "Y"),
                 (thin_e, "E", "V", "X"), (closed(thin(c["cap_ox"]), thin(c["cap_red"])), f"Capacitive {tag}", "mA", "Y")]
    w = book("CV_kinetics_map", cols)
    k = 4 * (len(data["curves"]) - 1)
    gp, gl = graph("CV_capacitive", "Potential (V)", "Current (mA)", "line")
    q = gl.add_plot(w, coly=k + 3, colx=k + 2, type="l")
    q.color = red
    q.set_cmd("-w 0", "-pf 1", "-pfb color(230,176,170)")
    q = gl.add_plot(w, coly=k + 1, colx=k, type="l")
    q.color = blue
    q.set_cmd("-w 1200")
    gl.set_xlim(*pad(e, 0.03))
    lo, hi = pad(cols[k + 1][0] + cols[k + 3][0])
    gl.set_ylim(lo, hi + 0.15 * (hi - lo))
    note = {"qualitative": " (qualitative)", "bad": " (not reliable)"}.get(data["quality"], "")
    finish(gp, [f"\\l(2) Total, {data['rates'][-1]:g} mV/s", f"\\l(1) Capacitive {data['cap'][-1]:.1f}%{note}"])
    corner(gp, False)

    # ---- 4. 各扫速的贡献（堆叠柱）。横轴用序号，刻度文字从工作表取，柱子才等距
    cap, n = data["cap"], len(data["cap"])
    w = book("CV_contribution", [([float(k + 1) for k in range(n)], "No.", "", "X"), (cap, "Capacitive", "%", "Y"),
                                 ([100 - v for v in cap], "Diffusion", "%", "Y"),
                                 ([f"{v:g}" for v in data["rates"]], "Scan rate", "mV/s", "N")])
    bk = w.get_book().name
    gp, gl = graph("CV_contribution", "Scan rate (mV s\\+(-1))", "Contribution (%)", "stackcolumn")
    lt(gp, f"plotxy iy:=[{bk}]data!(1,2:3) plot:=213 ogl:=[{gp.name}]1!")
    gl.axis("x").title, gl.axis("y").title = "Scan rate (mV s\\+(-1))", "Contribution (%)"
    gl.set_xlim(0.4, n + 0.6)
    gl.set_ylim(0, 125, 20)
    finish(gp, ["\\l(1) Capacitive" + note, "\\l(2) Diffusion"], "layer.x.inc=1", "layer.x.minorTicks=0", "layer.x.label.type=2",
           f"layer.x.label.dataset$={bk}_D")
    corner(gp, True)
    return made


def main():
    import json
    import originpro as op
    made = build_project(op, json.loads(DATA_JSON))
    print("ECSuite CV kinetics: %d workbooks, %d graphs created." % (len(made["books"]), len(made["graphs"])))
    for w in made["warnings"]:
        print("ECSuite warning:", w)
    return made


if DATA_JSON is not None:
    RESULT = main()
