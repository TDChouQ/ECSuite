# -*- coding: utf-8 -*-
"""
新威（Neware）BTS 工步文件（.xml）的生成。

取自 battery-test-methods skill 的 neware_steps.py（gen 部分），只保留 BTS 客户端“编辑格式”。
单位都是从真实工步文件和测试数据反推、并在 BTS 的工步编辑器里打开核对过的：
  时间 ms；电压 0.1 mV（Value=100 即 0.01 V）；电流 mA（正数，方向由工步类型决定）；倍率 C；
  SCQ = 活性物质质量（µg，取整）；SCQ_F = 质量(mg) × 1e-5；SpecificCap = 标称比容量 mAh/g。
  跳转条件：type=1 为电压，CmpType 3 “>”、4 “≥”、5 “<”、6 “≤”；跳转优先于本步的截止电压。
  循环工步的 Cycle_Count 是循环体总共执行的遍数。
文件用 GB2312 编码、CRLF 换行、两空格缩进，和 BTS 客户端保存的一样。

描述（spec）的写法和 skill 的 YAML 描述相同，例如：
    {"barcode": "G-01", "mass_mg": 1.2, "specific_capacity": 372, "record_interval": 30,
     "protect": {"v_upper": 3.5, "v_lower": -0.5},
     "steps": [{"type": "rest", "time": 180},
               {"type": "cc_dchg", "rate": 0.1, "stop_v": 0.01, "label": "loop"}, ...,
               {"type": "cycle", "from": "loop", "count": 3}, {"type": "end"}]}
"""
from __future__ import annotations

import datetime as _dt
import re
import uuid
import xml.etree.ElementTree as ET

STEP_TYPES = {1: "cc_chg", 2: "cc_dchg", 4: "rest", 5: "cycle", 6: "end"}   # 只生成实测验证过的类型
TYPE_BY_NAME = {v: k for k, v in STEP_TYPES.items()}
CMP_BY_OP = {">": 3, ">=": 4, "≥": 4, "<": 5, "<=": 6, "≤": 6}

# BTS 8 写出的 User_Info（变量表），用到跳转条件时一并写出。
_USER_VARS_BASE = [
    "Voltage", "VolMax", "VolMin", "Current", "CurMax", "CurMin", "StepTime", "TestTime",
    "Ah", "ChargeAh", "DischargeAh", "SumAh", "Wh", "ChargeWh", "DischargeWh", "SumWh",
    "AuxVMax", "AuxVMin", "AuxTMax", "AuxTMin", "MMAuxCur", "StepIndex", "CycleIndex",
    "ACIR", "EnvT", "CycleVMax",
]
_LS = ["Voltage", "VolMax", "VolMin", "Current", "CurMax", "CurMin", "StepTime", "Ah",
       "ChargeAh", "DischargeAh", "Wh", "ChargeWh", "DischargeWh", "AuxVMax", "AuxVMin",
       "AuxTMax", "AuxTMin", "MMAuxCur", "StepIndex", "CycleIndex", "ACIR", "EnvT"]
USER_VARS = (_USER_VARS_BASE + ["LS_" + s for s in _LS] + ["LC_" + s for s in _LS]
             + ["User%d" % i for i in range(1, 101)])

DEFAULT_CLIENT = "BTS Client 8.0.0.530(2024.02.23)(R3)"
CND_DEFAULT_ATTRS = {"Function": "0", "TimeGoto": "0", "ThrowParam": " 0",
                     "GlobleUserID": "2147483647", "GLobleType": "1",
                     "GlobalVar": "2147483647", "Aux": "0"}
CURRENT_DECIMALS = 3          # BTS 里电流保留 3 位小数（mA）


class SpecError(ValueError):
    """描述写错了（缺参数、引用了不存在的工步等）。"""


def num(x: float, decimals: int = 6) -> str:
    """去掉多余的 0：0.0560 → 0.056，1.0 → 1。"""
    s = f"{x:.{decimals}f}".rstrip("0").rstrip(".")
    return s if s not in ("", "-0") else "0"


def v_to_raw(v: float) -> str:
    return str(int(round(float(v) * 10000)))


def one_c_mA(mass_mg, specific_capacity):
    """1C 电流（mA）= 标称比容量 (mAh/g) × 质量 (mg) / 1000。缺一个就返回 None。"""
    if mass_mg and specific_capacity:
        return float(specific_capacity) * float(mass_mg) / 1000.0
    return None


def step_current_mA(rate: float, c1: float) -> float:
    """按倍率算出写进文件的电流（mA，3 位小数）。"""
    return round(float(rate) * c1, CURRENT_DECIMALS)


def _esc(v: str) -> str:
    return (v.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
            .replace('"', "&quot;"))


def serialize(root: ET.Element) -> bytes:
    """按 BTS 客户端的格式输出：GB2312、CRLF、两空格缩进，文件末尾没有换行。"""
    lines = ['<?xml version="1.0" encoding="GB2312"?>']

    def emit(e: ET.Element, depth: int) -> None:
        pad = "  " * depth
        attrs = "".join(f' {k}="{_esc(v)}"' for k, v in e.attrib.items())
        kids = list(e)
        if kids:
            lines.append(f"{pad}<{e.tag}{attrs}>")
            for c in kids:
                emit(c, depth + 1)
            lines.append(f"{pad}</{e.tag}>")
        elif re.fullmatch(r"Step\d+", e.tag):      # 空工步（结束）写成成对标签
            lines.append(f"{pad}<{e.tag}{attrs}>")
            lines.append(f"{pad}</{e.tag}>")
        else:
            lines.append(f"{pad}<{e.tag}{attrs} />")

    emit(root, 0)
    text = "\r\n".join(lines)
    try:
        return text.encode("gb2312")
    except UnicodeEncodeError as exc:
        raise SpecError(f"有字符不能用 GB2312 编码（BTS 文件要求）：{text[exc.start:exc.end]!r}") from None


def _sub(parent, tag, **attrs):
    e = ET.SubElement(parent, tag)
    for k, v in attrs.items():
        e.set(k, str(v))
    return e


def _labels(steps):
    return {str(s["label"]): i for i, s in enumerate(steps, 1) if s.get("label")}


def resolve(steps, x, where: str) -> int:
    """工步引用（步号或 label）→ 步号。"""
    labels = _labels(steps)
    if isinstance(x, int):
        n = x
    elif str(x) in labels:
        n = labels[str(x)]
    elif str(x).isdigit():
        n = int(x)
    else:
        raise SpecError(f"{where}：找不到工步 {x!r}")
    if not 1 <= n <= len(steps):
        raise SpecError(f"{where}：工步号 {n} 超出范围 1–{len(steps)}")
    return n


def build_xml(spec: dict, warnings: list | None = None, now: _dt.datetime | None = None,
              guid: str | None = None) -> ET.Element:
    """描述 → BTS 工步 XML 树。提示写进 warnings。now、guid 只在测试里固定下来用。"""
    warn = warnings.append if warnings is not None else (lambda _m: None)
    steps = spec.get("steps") or []
    if not steps:
        raise SpecError("描述里没有工步")
    mass = spec.get("mass_mg")
    cap = spec.get("specific_capacity")
    c1 = one_c_mA(mass, cap)
    rec_ms = int(round(float(spec.get("record_interval", 30)) * 1000))
    prot = spec.get("protect") or {}

    root = ET.Element("root")
    cfg = _sub(root, "config", type="Step File", version="17", client_version=DEFAULT_CLIENT,
               date=(now or _dt.datetime.now()).strftime("%Y%m%d%H%M%S"), Guid=guid or str(uuid.uuid4()))
    head = _sub(cfg, "Head_Info")
    _sub(head, "Operate", Value="66")
    _sub(head, "Scale", Value="1")
    _sub(head, "Start_Step", Value="1", Hide_Ctrl_Step="0")
    _sub(head, "Creator", Value=str(spec.get("creator", "")))
    _sub(head, "PN", Value=str(spec.get("barcode", "")))
    if spec.get("remark"):
        _sub(head, "Remark", Value=str(spec["remark"]))
    if mass is not None:
        _sub(head, "RateType", Value="104")
        _sub(head, "SCQ", Value=str(int(round(float(mass) * 1000))))
        _sub(head, "SCQ_F", Value=f"{float(mass) * 1e-5:.6G}")
    if cap is not None:
        _sub(head, "SpecificCap", Value=num(float(cap), 6))

    wp = _sub(cfg, "Whole_Prt")
    if prot:
        p = _sub(_sub(wp, "Protect"), "Main")
        v = _sub(p, "Volt")
        if "v_upper" in prot:
            _sub(v, "Upper", Value=v_to_raw(prot["v_upper"]))
        if "v_lower" in prot:
            _sub(v, "Lower", Value=v_to_raw(prot["v_lower"]))
    _sub(_sub(_sub(wp, "Record"), "Main"), "Time", Value=str(rec_ms))

    info = _sub(cfg, "Step_Info", Num=str(len(steps)))
    any_cnd = False
    for i, s in enumerate(steps, 1):
        tname = str(s.get("type", "")).lower()
        if tname not in TYPE_BY_NAME:
            raise SpecError(f"第 {i} 步：不认识的类型 {s.get('type')!r}")
        code = TYPE_BY_NAME[tname]
        st = _sub(info, f"Step{i}", Step_ID=str(i), Step_Type=str(code))
        if code == 6:
            continue
        if code == 5:
            o = _sub(_sub(st, "Limit"), "Other")
            _sub(o, "Start_Step", Value=str(resolve(steps, s.get("from"), f"第 {i} 步的循环起点")))
            cnt = int(s.get("count", 1))
            if cnt < 1:
                raise SpecError(f"第 {i} 步：循环次数至少为 1（表示循环体总共执行的遍数）")
            _sub(o, "Cycle_Count", Value=str(cnt))
            continue
        lim = _sub(st, "Limit")
        main = _sub(lim, "Main")
        if code in (1, 2):
            rate, cur = s.get("rate"), s.get("current_mA")
            if rate is None and cur is None:
                raise SpecError(f"第 {i} 步：要给倍率或电流")
            if cur is None:
                if c1 is None:
                    raise SpecError("新威程序按倍率设定电流，需要活性物质质量和标称比容量")
                cur = step_current_mA(rate, c1)
            if float(cur) <= 0:
                raise SpecError(f"第 {i} 步：电流算出来是 {cur} mA（保留 3 位小数后为 0），质量或倍率太小")
            _sub(main, "Curr", Value=num(float(cur), 7))
            if rate is not None:
                _sub(main, "Rate", Value=num(float(rate), 6))
        if s.get("time") is not None:
            _sub(main, "Time", Value=str(int(round(float(s["time"]) * 1000))))
        elif code == 4:
            raise SpecError(f"第 {i} 步静置：要给时长")
        if s.get("stop_v") is not None:
            _sub(main, "Stop_Volt", Value=v_to_raw(s["stop_v"]))
        if code in (1, 2) and s.get("stop_v") is None and s.get("time") is None and not s.get("jumps"):
            warn(f"第 {i} 步没有截止电压、时长或跳转条件，只能靠保护参数停下。")
        if len(main) == 0:
            lim.remove(main)
        jumps = s.get("jumps") or []
        if jumps:
            any_cnd = True
            o = _sub(lim, "Other", CndCount=str(len(jumps)))
            for k, j in enumerate(jumps, 1):
                m = re.fullmatch(r"\s*V\s*(>=|<=|≥|≤|>|<)\s*([-\d.]+)\s*(V)?\s*", str(j.get("if", "")))
                if not m:
                    raise SpecError(f"第 {i} 步的跳转条件 {j.get('if')!r} 看不懂（只支持电压条件）")
                c = _sub(o, f"Cnd{k}", type="1", Function=CND_DEFAULT_ATTRS["Function"],
                         CmpType=str(CMP_BY_OP[m.group(1)]),
                         Jump_Line=str(resolve(steps, j.get("goto"), f"第 {i} 步的跳转")),
                         Value=v_to_raw(m.group(2)))
                for a in ("TimeGoto", "ThrowParam", "GlobleUserID", "GLobleType", "GlobalVar", "Aux"):
                    c.set(a, CND_DEFAULT_ATTRS[a])

    if any_cnd:
        ui = _sub(cfg, "User_Info", Count=str(len(USER_VARS)))
        for k, n in enumerate(USER_VARS, 1):
            _sub(ui, f"VAR{k}", User_Name=n, User_Remark=n)
    sm = _sub(cfg, "SMBUS")
    _sub(sm, "SMBUS_Info", Num="0", AdjacentInterval="0")
    check_program(spec, warn)
    return root


def check_program(spec: dict, warn) -> None:
    """常见错误：最后一步不是结束、循环起点在本步之后、截止电压不在保护范围内。"""
    steps = spec.get("steps") or []
    if str(steps[-1].get("type")).lower() != "end":
        warn("最后一步不是“结束”。")
    prot = spec.get("protect") or {}
    lo, up = prot.get("v_lower"), prot.get("v_upper")
    for i, s in enumerate(steps, 1):
        if str(s.get("type")).lower() == "cycle" and resolve(steps, s.get("from"), f"第 {i} 步的循环起点") >= i:
            raise SpecError(f"第 {i} 步：循环的起点必须在本步之前")
        sv = s.get("stop_v")
        if sv is not None and ((lo is not None and float(sv) <= float(lo))
                               or (up is not None and float(sv) >= float(up))):
            warn(f"第 {i} 步截止电压 {num(float(sv))} V 不在保护范围 {num(float(lo))}–{num(float(up))} V 之内，"
                 f"会先触发保护停机。")


def generate(spec: dict, warnings: list | None = None, **kw) -> bytes:
    """描述 → BTS 可导入的 .xml 文件字节（GB2312）。"""
    return serialize(build_xml(spec, warnings, **kw))
