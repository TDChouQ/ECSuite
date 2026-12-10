# -*- coding: utf-8 -*-
"""
东华（DH7000 系列）电化学工作站方法 XML 生成器。

注意：东华「恒电流」节点中 ParamId=25（ParamName="阶跃电位(V)"）的数值单位
根据实测导出模板推断为毫安（mA，负值表示放电、正值表示充电），程序已按 A → mA
自动换算；首次在新仪器或新软件版本上运行前请在工作站软件中打开核对电流数值与单位。
"""
import copy
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

from .protocol import (
    CVParams,
    InsituParams,
    Step,
    fmt_num,
    validate_cv,
    validate_insitu,
)


def _resources_dir() -> Path:
    """定位打包后或源码目录中的 ecsuite/resources/donghua。"""
    base = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parents[3]))
    cand = base / "ecsuite" / "resources" / "donghua"
    if cand.is_dir():
        return cand
    return Path(__file__).resolve().parents[2] / "resources" / "donghua"


def _load_template(filename: str) -> ET.Element:
    path = _resources_dir() / filename
    return ET.fromstring(path.read_bytes())


def _find_experiment_node(parent: ET.Element, exp_name: str) -> ET.Element:
    for node in parent.findall("ExperimentInfo"):
        bv = node.find("BaseView")
        if bv is not None and bv.attrib.get("ExperimentName") == exp_name:
            return node
    raise RuntimeError(f"东华 XML 模板中缺少实验节点：{exp_name}")


def _set_ui_param(exp_node: ET.Element, param_id: str, value: str):
    """按 ParamId 修改 BaseView/UIParamList/UIParam 的 ParamValue。"""
    param_list = exp_node.find("./BaseView/UIParamList")
    if param_list is None:
        raise RuntimeError("东华 XML 节点缺少 BaseView/UIParamList。")
    for elem in param_list.findall("UIParam"):
        if elem.attrib.get("ParamId") == str(param_id):
            elem.attrib["ParamValue"] = str(value)
            return
    raise RuntimeError(f"东华 XML 节点中未找到 ParamId={param_id!r}。")


def _resolve_ui_param_id(
    exp_node: ET.Element,
    *,
    param_id: str | None = None,
    param_name: str | None = None,
    value_list: str | None = None,
) -> str:
    """从模板节点校验/解析 ParamId（支持按 ParamId 或 ParamName+ParamValueList 消歧）。"""
    param_list = exp_node.find("./BaseView/UIParamList")
    if param_list is None:
        raise RuntimeError("东华 XML 节点缺少 BaseView/UIParamList。")
    for elem in param_list.findall("UIParam"):
        if param_id is not None and elem.attrib.get("ParamId") != str(param_id):
            continue
        if param_name is not None and elem.attrib.get("ParamName", "").strip() != param_name.strip():
            continue
        if value_list is not None and elem.attrib.get("ParamValueList") != value_list:
            continue
        return elem.attrib["ParamId"]
    raise RuntimeError(
        f"东华 XML 模板未匹配到参数：id={param_id}, name={param_name}, list={value_list}"
    )


def _strip_child_experiments(loop_node: ET.Element) -> ET.Element:
    node = copy.deepcopy(loop_node)
    for ch in list(node.findall("ExperimentInfo")):
        node.remove(ch)
    _set_ui_param(node, "45", "1")
    return node


def _serialize_donghua_xml(root: ET.Element) -> bytes:
    """保持与东华导出文件一致的声明、2 空格缩进、UTF-8（无 BOM）和 CRLF 换行。"""
    for bv in root.iter("BaseView"):
        if "OpenCircuitValue" in bv.attrib:
            bv.attrib["OpenCircuitValue"] = "0"
    ET.indent(root, space="  ")
    body = ET.tostring(root, encoding="unicode", short_empty_elements=True)
    text = '<?xml version="1.0"?>\n' + body
    return text.replace("\r\n", "\n").replace("\n", "\r\n").encode("utf-8")


def _build_eis_node(eis_tpl: ET.Element, step: Step, p: InsituParams) -> ET.Element:
    node = copy.deepcopy(eis_tpl)
    id_fh = _resolve_ui_param_id(node, param_id="34", param_name="开始频率(Hz)")
    id_fl = _resolve_ui_param_id(node, param_id="35", param_name="结束频率(Hz)")
    id_amp = _resolve_ui_param_id(node, param_id="36", param_name="振幅(V RMS)")
    id_pts = _resolve_ui_param_id(node, param_id="38", param_name="点数")
    id_qt = _resolve_ui_param_id(node, param_id="43", param_name="测量延迟(s)")
    id_ei = _resolve_ui_param_id(node, param_id="25", param_name="最初电位(V)")
    id_vs = _resolve_ui_param_id(node, param_id="11", param_name="对于", value_list="vs Ref|vs OC")

    _set_ui_param(node, id_fh, fmt_num(p.f_high))
    _set_ui_param(node, id_fl, fmt_num(p.f_low))
    _set_ui_param(node, id_amp, fmt_num(p.amp))
    _set_ui_param(node, id_pts, str(int(p.pts_per_decade)))
    _set_ui_param(node, id_qt, fmt_num(p.qt))
    if step.target is None:
        _set_ui_param(node, id_ei, "0")
        _set_ui_param(node, id_vs, "vs OC")
    else:
        _set_ui_param(node, id_ei, fmt_num(step.target))
        _set_ui_param(node, id_vs, "vs Ref")
    return node


def _build_cp_node(cp_tpl: ET.Element, step: Step, p: InsituParams) -> ET.Element:
    node = copy.deepcopy(cp_tpl)
    id_curr = _resolve_ui_param_id(node, param_id="25", param_name="阶跃电位(V)")
    id_intv = _resolve_ui_param_id(node, param_id="66", param_name="每点时间(s)")
    id_dur = _resolve_ui_param_id(node, param_id="10", param_name="持续时间(s)")
    id_v = _resolve_ui_param_id(node, param_id="77", param_name="电位(V)")
    id_cmp = _resolve_ui_param_id(node, param_id="76", param_name="电位(V)", value_list="None|≥|≤")
    id_prio = _resolve_ui_param_id(node, param_id="165", param_name="优先级", value_list="电压|时间")

    current_ma = p.current * 1000.0
    signed_ma = -current_ma if step.direction == "D" else current_ma
    cmp_sym = "≤" if step.direction == "D" else "≥"

    _set_ui_param(node, id_curr, fmt_num(signed_ma))
    _set_ui_param(node, id_intv, fmt_num(p.cp_interval))
    _set_ui_param(node, id_dur, fmt_num(p.cp_time_limit))
    _set_ui_param(node, id_v, fmt_num(step.target))
    _set_ui_param(node, id_cmp, cmp_sym)
    _set_ui_param(node, id_prio, "电压")
    return node


def render_insitu_xml(steps: list[Step], p: InsituParams) -> bytes:
    """
    将原位 EIS 步骤列表渲染为东华方法 XML（UTF-8 bytes，CRLF）。

    层级结构与参考文件一致：
    外层「循环试验」(1次) 包含 3 个子「循环试验」(各 1 次)：
      1. 化成与 OCP EIS（formation）
      2. 第一方向步进（step1）
      3. 第二方向步进（step2）
    """
    errors = validate_insitu(p)
    if errors:
        raise ValueError("无法生成东华原位 EIS XML：\n" + "\n".join(f"- {e}" for e in errors))

    tpl = _load_template("insitu_template.xml")
    loop_tpl = tpl.find("ExperimentInfo")
    eis_tpl = _find_experiment_node(loop_tpl, "控制电位EIS")
    cp_tpl = _find_experiment_node(loop_tpl, "恒电流")

    # 按 phase 分组（保持出现顺序，空分组省略）
    grouped: list[tuple[str, list[Step]]] = []
    phase_map: dict[str, list[Step]] = {}
    for st in steps:
        ph = st.phase or "default"
        if ph not in phase_map:
            phase_map[ph] = []
            grouped.append((ph, phase_map[ph]))
        phase_map[ph].append(st)

    outer_loop = _strip_child_experiments(loop_tpl)
    for _, ph_steps in grouped:
        block_loop = _strip_child_experiments(loop_tpl)
        for st in ph_steps:
            if st.kind == "eis":
                block_loop.append(_build_eis_node(eis_tpl, st, p))
            elif st.kind == "cp":
                block_loop.append(_build_cp_node(cp_tpl, st, p))
            else:
                raise ValueError(f"东华原位 EIS XML 不支持的步骤类型：{st.kind!r}")
        outer_loop.append(block_loop)

    root = ET.Element("ExperimentParam")
    root.append(copy.deepcopy(tpl.find("InstrumentType")))
    root.append(outer_loop)
    return _serialize_donghua_xml(root)


def render_cv_xml(steps: list[Step], p: CVParams) -> bytes:
    """
    将多扫速 CV 步骤列表渲染为东华方法 XML（UTF-8 bytes，CRLF）。

    外层「循环试验」(1次) 包含若干「循环伏安法(Multiple CV)」子节点（每个扫速一个）。
    """
    errors = validate_cv(p)
    if errors:
        raise ValueError("无法生成东华 CV XML：\n" + "\n".join(f"- {e}" for e in errors))

    tpl = _load_template("cv_template.xml")
    loop_tpl = tpl.find("ExperimentInfo")
    cv_tpl = _find_experiment_node(loop_tpl, "循环伏安法(Multiple CV)")

    outer_loop = _strip_child_experiments(loop_tpl)
    cv_steps = [st for st in steps if st.kind == "cv"]
    if not cv_steps:
        raise ValueError("CV 步骤列表为空，无法生成东华 CV XML。")

    id_init_v = _resolve_ui_param_id(cv_tpl, param_id="48", param_name="最初电位(V)")
    id_v1 = _resolve_ui_param_id(cv_tpl, param_id="49", param_name="顶点电位1")
    id_v2 = _resolve_ui_param_id(cv_tpl, param_id="50", param_name="顶点电位2")
    id_end_v = _resolve_ui_param_id(cv_tpl, param_id="51", param_name="最终电位(V)")
    id_qt = _resolve_ui_param_id(cv_tpl, param_id="57", param_name="静置时间(s)")
    id_rate = _resolve_ui_param_id(cv_tpl, param_id="44", param_name="扫描速率(V/s)")
    id_cyc = _resolve_ui_param_id(cv_tpl, param_id="56", param_name="循环次数")
    id_intv = _resolve_ui_param_id(cv_tpl, param_id="175", param_name="电位间隔(mV)")
    id_init_vs = _resolve_ui_param_id(cv_tpl, param_id="52", param_name="最初电位(V)", value_list="vs Ref|vs OC")
    id_v1_vs = _resolve_ui_param_id(cv_tpl, param_id="53", param_name="顶点电位1", value_list="vs Ref|vs OC")
    id_v2_vs = _resolve_ui_param_id(cv_tpl, param_id="54", param_name="顶点电位2", value_list="vs Ref|vs OC")
    id_end_vs = _resolve_ui_param_id(cv_tpl, param_id="55", param_name="最终电位(V)", value_list="vs Ref|vs OC")
    id_init_use = _resolve_ui_param_id(cv_tpl, param_id="61", param_name="最初电位(V)", value_list="最初电位(V)|不使用")
    id_end_use = _resolve_ui_param_id(cv_tpl, param_id="62", param_name="最终电位(V)", value_list="最终电位(V)|不使用")

    for idx, st in enumerate(cv_steps):
        node = copy.deepcopy(cv_tpl)
        v1 = st.extra["vertex1"]
        v2 = st.extra["vertex2"]
        use_ocp = (idx == 0 and bool(st.extra.get("from_ocp", p.from_ocp)))

        if use_ocp:
            _set_ui_param(node, id_init_v, "0")
            _set_ui_param(node, id_init_vs, "vs OC")
            _set_ui_param(node, id_init_use, "最初电位(V)")
        else:
            # 当 from_ocp=True 时后续步忽略自定义 start，填 vertex1；from_ocp=False 时填 p.start
            init_val = v1 if p.from_ocp else p.start
            _set_ui_param(node, id_init_v, fmt_num(init_val))
            _set_ui_param(node, id_init_vs, "vs Ref")
            if idx == 0 and abs(p.start - v1) > 1e-9:
                _set_ui_param(node, id_init_use, "最初电位(V)")
            else:
                _set_ui_param(node, id_init_use, "不使用")

        _set_ui_param(node, id_v1, fmt_num(v1))
        _set_ui_param(node, id_v2, fmt_num(v2))
        _set_ui_param(node, id_end_v, fmt_num(p.end))
        _set_ui_param(node, id_v1_vs, "vs Ref")
        _set_ui_param(node, id_v2_vs, "vs Ref")
        _set_ui_param(node, id_end_vs, "vs Ref")
        _set_ui_param(node, id_end_use, "不使用")
        _set_ui_param(node, id_qt, fmt_num(p.qt))
        _set_ui_param(node, id_rate, fmt_num(st.extra["v"]))
        _set_ui_param(node, id_cyc, str(int(st.extra["cycles"])))
        _set_ui_param(node, id_intv, fmt_num(p.sample_interval * 1000.0))

        outer_loop.append(node)

    root = ET.Element("ExperimentParam")
    root.append(copy.deepcopy(tpl.find("InstrumentType")))
    root.append(outer_loop)
    return _serialize_donghua_xml(root)
