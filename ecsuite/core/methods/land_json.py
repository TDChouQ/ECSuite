# -*- coding: utf-8 -*-
"""
蓝电（LAND）工步方案的生成：输出 LANDProc 能“Json 导入”的 .json，导入后在 LANDProc 里另存为 .spi。

取自 battery-test-methods skill 的 land_spi.py（gen 部分）。已在 LANDProc 里核对过：
导入后另存的 .spi 再读回来和描述一致；倍率工步的 MainParam1 是 C，恒流工步的 MainParam1 是 A；
循环工步的“循环次数”是循环体总共执行的遍数。倍率按启动通道时填的活性物质质量和比容量换算。
蓝电的跳转条件还没有样例，所以每个工步只能有一个结束条件（时长或截止电压），也不生成跳转。
"""
from __future__ import annotations

import copy
import json

from .neware_xml import SpecError, resolve

GEN_MODES = {"rest": 112, "rate_dchg": 117, "rate_chg": 118, "cc_dchg": 2, "cc_chg": 3}
MODE_NAMES = {112: "静置", 117: "倍率放电", 118: "倍率充电", 2: "恒流放电", 3: "恒流充电", 146: "循环"}

# LANDProc 导出的方案（静置、倍率放电、静置、倍率充电、循环），生成时拿它的字段当样板
TEMPLATE_JSON = r'''{"GeneralAttribute":{"Version":"V1.0.0.2","SpiName":"未命名","SupplierId":1,"SupplierName":"武汉蓝电-串口版","SpiCreator":""},"RealStep":[{"StepNo":1,"StepMode":112,"ModeDesc":"静置","MainParam1":0.0,"strMainParam1":"","MainParam2ExDesc":"","MainParam3ExDesc":"","MainParam1Desc":"","MainParam1Ex":0,"MainParam1ExDesc":"","MainParam2Valid":false,"MainParam2":0.0,"MainParam2Desc":"","MainParam3":0.0,"MainParam4":0.0,"MainParam5":"","MainParam6":"","CurrentRange":0.0,"IsAbsRange":true,"EndCond":[[{"TypeId":1,"TypeDesc":"单步时间","CompSymbol":6,"CompSymbolDesc":"→","Value":60.0,"SubLmtType":0,"ExpressionVar":""}]],"LogCond":{"UsingDltTime":true,"DltTime":60.0,"UsingDltVoltage":false,"DltVoltage":0.0,"UsingDltCurrent":false,"DltCurrent":0.0},"SafeCond":[]},{"StepNo":2,"StepMode":117,"ModeDesc":"倍率放电","MainParam1":0.1,"strMainParam1":"","MainParam2ExDesc":"","MainParam3ExDesc":"","MainParam1Desc":"主参数","MainParam1Ex":0,"MainParam1ExDesc":"C","MainParam2Valid":false,"MainParam2":0.0,"MainParam2Desc":"限制参数","MainParam3":0.0,"MainParam4":0.0,"MainParam5":"","MainParam6":"","CurrentRange":0.0,"IsAbsRange":true,"EndCond":[[{"TypeId":2,"TypeDesc":"电压*","CompSymbol":0,"CompSymbolDesc":"≤","Value":0.01,"SubLmtType":0,"ExpressionVar":""}]],"LogCond":{"UsingDltTime":true,"DltTime":60.0,"UsingDltVoltage":false,"DltVoltage":0.0,"UsingDltCurrent":false,"DltCurrent":0.0},"SafeCond":[]},{"StepNo":3,"StepMode":112,"ModeDesc":"静置","MainParam1":0.0,"strMainParam1":"","MainParam2ExDesc":"","MainParam3ExDesc":"","MainParam1Desc":"","MainParam1Ex":0,"MainParam1ExDesc":"","MainParam2Valid":false,"MainParam2":0.0,"MainParam2Desc":"","MainParam3":0.0,"MainParam4":0.0,"MainParam5":"","MainParam6":"","CurrentRange":0.0,"IsAbsRange":true,"EndCond":[[{"TypeId":1,"TypeDesc":"单步时间","CompSymbol":6,"CompSymbolDesc":"→","Value":60.0,"SubLmtType":0,"ExpressionVar":""}]],"LogCond":{"UsingDltTime":true,"DltTime":60.0,"UsingDltVoltage":false,"DltVoltage":0.0,"UsingDltCurrent":false,"DltCurrent":0.0},"SafeCond":[]},{"StepNo":4,"StepMode":118,"ModeDesc":"倍率充电","MainParam1":0.1,"strMainParam1":"","MainParam2ExDesc":"","MainParam3ExDesc":"","MainParam1Desc":"主参数","MainParam1Ex":0,"MainParam1ExDesc":"C","MainParam2Valid":false,"MainParam2":0.0,"MainParam2Desc":"限制参数","MainParam3":0.0,"MainParam4":0.0,"MainParam5":"","MainParam6":"","CurrentRange":0.0,"IsAbsRange":true,"EndCond":[[{"TypeId":2,"TypeDesc":"电压*","CompSymbol":1,"CompSymbolDesc":"≥","Value":2.0,"SubLmtType":0,"ExpressionVar":""}]],"LogCond":{"UsingDltTime":true,"DltTime":60.0,"UsingDltVoltage":false,"DltVoltage":0.0,"UsingDltCurrent":false,"DltCurrent":0.0},"SafeCond":[]}],"OtherStep":[{"StepNo":5,"StepMode":146,"ModeDesc":"循环","bParam1":false,"bParam1Desc":"","bParam2":false,"bParam2Desc":"","nParam1":3,"nParam1Desc":"循环次数","nParam2":2,"nParam2Desc":"循环自步号","nParam3":0,"nParam3Desc":"","nParam4":0,"nParam4Desc":"","fParam1":0.0,"fParam1Desc":"","fParam2":0.0,"fParam2Desc":"","fParam3":0.0,"fParam3Desc":"","fParam4":0.0,"fParam4Desc":"","fParam5":0.0,"fParam5Desc":"","fParam6":0.0,"fParam6Desc":"","Param1":"","Param1Desc":"","Param2":"","Param3":"","LogCond":{"UsingDltTime":false,"DltTime":0.0,"UsingDltVoltage":false,"DltVoltage":0.0,"UsingDltCurrent":false,"DltCurrent":0.0}}],"GlobalConfig":[{"GlobalConfigType":1,"GlobalConfigTypeDesp":"单位方案","nParam1":2,"nParam1Desp":"基于uA","fParam1":0.0,"fParam2":0.0,"fParam3":0.0,"fParam4":0.0,"fParam5":0.0,"fParam6":0.0,"bParam1":false,"strbParam1Desc":"","bParam2":false,"strbParam2Desc":"","bParam3":false,"strbParam3Desc":"","bParam4":false,"strbParam4Desc":"","bParam5":false,"strbParam5Desc":"","bParam6":false,"strbParam6Desc":""},{"GlobalConfigType":2,"GlobalConfigTypeDesp":"电压保护","nParam1":0,"nParam1Desp":"","fParam1":-0.01,"fParam2":5.0,"fParam3":0.0,"fParam4":0.0,"fParam5":0.0,"fParam6":0.0,"bParam1":true,"strbParam1Desc":"欠压","bParam2":true,"strbParam2Desc":"过压","bParam3":false,"strbParam3Desc":"超电压量程保护(约101.5%)","bParam4":false,"strbParam4Desc":"电压保护延迟生效(s)","bParam5":false,"strbParam5Desc":"","bParam6":false,"strbParam6Desc":""},{"GlobalConfigType":3,"GlobalConfigTypeDesp":"电流保护","nParam1":0,"nParam1Desp":"","fParam1":0.0001,"fParam2":0.0001,"fParam3":0.0,"fParam4":0.0,"fParam5":0.0,"fParam6":0.0,"bParam1":true,"strbParam1Desc":"充电","bParam2":true,"strbParam2Desc":"放电","bParam3":false,"strbParam3Desc":"超电流量程保护(约101.5%)","bParam4":false,"strbParam4Desc":"","bParam5":false,"strbParam5Desc":"","bParam6":false,"strbParam6Desc":""}],"GlobalConfig_VarConfig":{"Cn_Cnomi":0.0,"CnomiDesc":"额定容量","Cr_Creal_From":1,"Cr_Creal_To":3,"Cr_HowGet":2,"CrHowGetDesc":"充电实际容量_最大值","Dr_Dreal_From":1,"Dr_Dreal_To":3,"Dr_HowGet":2,"DrHowGetDesc":"放电实际容量_最大值","DsDstd":1,"DsDstdDesc":"取自Dp/D_prev","Ug_Ugiven":0.5,"UgDesc":"定点电压百分比","ProtectMode":0,"LogCond":{"UsingDltTime":false,"DltTime":0.0,"UsingDltVoltage":false,"DltVoltage":0.0,"UsingDltCurrent":false,"DltCurrent":0.0}},"GlobalConfig_CustomVar":{"bUserVoltage1":false,"UserVoltage1":0.0,"bUserVoltage2":false,"UserVoltage2":0.0,"bUserVoltage3":false,"UserVoltage3":0.0,"bUserVoltage4":false,"UserVoltage4":0.0,"bUserCurrent1":false,"UserCurrent1":0.0,"bUserCurrent2":false,"UserCurrent2":0.0,"bUserCurrent3":false,"UserCurrent3":0.0,"bUserCurrent4":false,"UserCurrent4":0.0},"GlobalNotes":[],"ExpVar":[]}'''


def gen_json(spec: dict, warnings: list | None = None) -> dict:
    """描述 → LANDProc 的 JSON（字典）。"""
    warn = warnings.append if warnings is not None else (lambda _m: None)
    tpl = json.loads(TEMPLATE_JSON)
    real_tpl = {s["StepMode"]: s for s in tpl["RealStep"]}
    cyc_tpl = tpl["OtherStep"][0]
    steps = spec.get("steps") or []
    if not steps:
        raise SpecError("描述里没有工步")
    log_s = float(spec.get("record_interval", 60))
    real, other = [], []
    for i, s in enumerate(steps, 1):
        t = str(s.get("type", "")).lower()
        if t == "cycle":
            c = copy.deepcopy(cyc_tpl)
            c["StepNo"] = i
            c["nParam1"] = int(s["count"])
            frm = resolve(steps, s.get("from"), f"第 {i} 步的循环起点")
            if frm >= i:
                raise SpecError(f"第 {i} 步：循环要回到前面的工步")
            c["nParam2"] = frm
            other.append(c)
            continue
        if t not in GEN_MODES:
            raise SpecError(f"第 {i} 步：蓝电方案不支持 {s.get('type')!r} 工步")
        if s.get("jumps"):
            raise SpecError(f"第 {i} 步：蓝电方案暂不支持跳转条件")
        mode = GEN_MODES[t]
        st = copy.deepcopy(real_tpl[112] if mode in (112, 2, 3) else real_tpl[117])
        st.update(StepNo=i, StepMode=mode, ModeDesc=MODE_NAMES[mode])
        if mode in (117, 118):
            st["MainParam1"] = float(s["rate"])
        elif mode in (2, 3):
            st["MainParam1"] = float(s["current_mA"]) / 1000.0
            st["MainParam1Desc"], st["MainParam2Desc"] = "主参数", "限制参数"
        cond = []
        if s.get("time") is not None:
            cond.append({"TypeId": 1, "TypeDesc": "单步时间", "CompSymbol": 6, "CompSymbolDesc": "→",
                         "Value": float(s["time"]), "SubLmtType": 0, "ExpressionVar": ""})
        if s.get("stop_v") is not None:
            ge = mode in (118, 3)
            cond.append({"TypeId": 2, "TypeDesc": "电压*", "CompSymbol": 1 if ge else 0,
                         "CompSymbolDesc": "≥" if ge else "≤", "Value": float(s["stop_v"]),
                         "SubLmtType": 0, "ExpressionVar": ""})
        if len(cond) != 1:
            raise SpecError(f"第 {i} 步：蓝电方案每个工步要有且只有一个结束条件（时长或截止电压）")
        st["EndCond"] = [cond]
        st["LogCond"] = dict(st["LogCond"], UsingDltTime=True, DltTime=float(s.get("record_interval", log_s)))
        real.append(st)
    tpl["RealStep"], tpl["OtherStep"] = real, other
    tpl["GeneralAttribute"]["SpiName"] = str(spec.get("name") or "未命名")
    prot = spec.get("protect") or {}
    lo, up = prot.get("v_lower"), prot.get("v_upper")
    for g in tpl["GlobalConfig"]:
        if g["GlobalConfigType"] == 2:
            g["bParam1"], g["bParam2"] = lo is not None, up is not None
            g["fParam1"] = float(lo if lo is not None else 0.0)
            g["fParam2"] = float(up if up is not None else 0.0)
        if g["GlobalConfigType"] == 3:
            g["bParam1"], g["bParam2"] = "i_chg_mA" in prot, "i_dchg_mA" in prot
            g["fParam1"] = float(prot.get("i_chg_mA", 0.0)) / 1000.0
            g["fParam2"] = float(prot.get("i_dchg_mA", 0.0)) / 1000.0
    for i, s in enumerate(steps, 1):
        sv = s.get("stop_v")
        if sv is not None and ((lo is not None and float(sv) <= float(lo)) or (up is not None and float(sv) >= float(up))):
            warn(f"第 {i} 步截止电压 {float(sv):g} V 不在保护范围 {float(lo):g}–{float(up):g} V 之内，会先触发保护停机。")
    return tpl


def generate(spec: dict, warnings: list | None = None) -> bytes:
    """描述 → .json 文件字节（UTF-8，紧凑格式，和 LANDProc 导出的一样）。"""
    return json.dumps(gen_json(spec, warnings), ensure_ascii=False, separators=(",", ":")).encode("utf-8")
