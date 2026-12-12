# -*- coding: utf-8 -*-
"""
把 DRT 结果输出成“Origin 脚本”：一个自带数据的 DRT_Origin.py。

Origin 的项目文件（.opju）是私有格式，只能由 Origin 自己保存，所以这里不直接写 .opju，
而是输出一个脚本：在任何装有 Origin 2021 及以上的电脑上运行它，就得到整理好的数据表和画好的图。
本程序所在的电脑不需要有 Origin，也不需要 originpro 包（Origin 自带 Python 和 originpro）。

建表画图的代码在 origin_script.py 里（它同时就是输出脚本的模板）。
"""
import json
import os

from .origin_script import spectrum_label, build_project, VIRIDIS, viridis   # noqa: F401（供外部使用）

FOLDER = "origin"
SCRIPT_NAME = "DRT_Origin.py"
README_NAME = "如何在Origin里生成图表.txt"
_MARK = "DATA_JSON = None  # @@DATA@@"

README_TEXT = """用 Origin 打开 DRT 结果（需要 Origin 2021 及以上，不需要另外安装任何东西）

1. 把压缩包解压，记下 DRT_Origin.py 的完整路径
2. 打开 Origin，新建一个空项目
3. 菜单 Window → Script Window，输入下面这一行后回车（路径换成你自己的）：

       run -pyf "D:\\你的文件夹\\origin\\DRT_Origin.py"

4. 等几秒到十几秒，工作簿和图就建好了，自己另存为 .opju 即可

脚本只往当前项目里添加工作簿和图，不会新建、关闭或保存项目，也不会改动已有的内容。

会得到：
  工作簿 DRT        工作表 all / initial / charge / discharge：第一列 tau，其余每列一条谱的 gamma
  工作簿 Nyquist    每条谱两列：Z'、-Z''
  图 DRT_all、DRT_initial / DRT_charge / DRT_discharge    gamma – tau 叠加图
  图 DRT_map、DRT_map_log                                  二维图（线性 / 对数色标）
  图 Nyquist
  工作簿 DRT_map、DRT_map_log、DRT_aux 是画二维图和色标用的辅助数据，分析请用工作簿 DRT。
"""


def pack_data(records, tau, G):
    """把 DRT 结果整理成可以写进 JSON 的字典。records 已按测量顺序排好，G 的行与之对应。"""
    import numpy as np

    def clean(a):
        return [None if not np.isfinite(v) else float(v) for v in np.asarray(a, dtype=float).ravel()]

    return dict(
        tau=clean(tau),
        spectra=[dict(index=int(r["index"]), group=r.get("group", ""),
                      voltage=None if not np.isfinite(r["voltage"]) else float(r["voltage"]),
                      file=r["file"], gamma=clean(g), z_re=clean(r["z_re"]), z_im=clean(r["z_im"]))
                 for r, g in zip(records, G)])


def _template(template_name="origin_script.py"):
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), template_name)
    with open(path, encoding="utf-8") as fh:
        return fh.read()


def make_script(data, template="origin_script.py"):
    """生成自带数据的脚本文本。数据以 JSON 形式嵌在脚本里（纯 ASCII），所以只需要这一个文件。"""
    text = _template(template)
    if text.count(_MARK) != 1:
        raise RuntimeError(f"{template} 里没有找到数据占位行")
    blob = json.dumps(data, ensure_ascii=True, separators=(",", ":"))
    if "'''" in blob:
        raise ValueError("数据里含有不能嵌入脚本的字符")
    return text.replace(_MARK, "DATA_JSON = r'''" + blob + "'''")


def write_origin_package(work_dir, data, *, template="origin_script.py",
                         script_name=SCRIPT_NAME, readme_text=README_TEXT):
    """在 work_dir/origin/ 下写出 Origin 脚本和使用说明，返回脚本路径。"""
    folder = os.path.join(work_dir, FOLDER)
    os.makedirs(folder, exist_ok=True)
    script = os.path.join(folder, script_name)
    with open(script, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(make_script(data, template=template))
    with open(os.path.join(folder, README_NAME), "w", encoding="utf-8-sig", newline="\r\n") as fh:
        fh.write(readme_text)
    return script
