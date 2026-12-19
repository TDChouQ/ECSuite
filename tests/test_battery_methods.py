# -*- coding: utf-8 -*-
"""电池测试程序生成（新威 .xml / 蓝电 .json）。"""
import datetime as dt
import json
import xml.etree.ElementTree as ET

import pytest

from ecsuite.core.methods import battery, land_json, neware_xml
from ecsuite.core.methods.battery import BatteryParams, SpecError


def _xml(data: bytes):
    text = data.decode("gb2312")
    assert text.startswith('<?xml version="1.0" encoding="GB2312"?>\r\n') and not text.endswith("\n")
    return ET.fromstring(text.split("?>", 1)[1])


def _steps(root):
    return list(root.find("config/Step_Info"))


def test_neware_formation_cycle_anode():
    g = battery.generate(BatteryParams(program="cycle", mass_mg=1.2, spec_cap=372, name="G-01",
                                       form_cycles=3, cycle_count=100), "neware")
    root = _xml(g.data)
    head = root.find("config/Head_Info")
    assert head.find("SCQ").get("Value") == "1200" and head.find("SCQ_F").get("Value") == "1.2E-05"
    assert head.find("SpecificCap").get("Value") == "372" and head.find("PN").get("Value") == "G-01"
    prot = root.find("config/Whole_Prt/Protect/Main/Volt")
    assert prot.find("Lower").get("Value") == "-4900" and prot.find("Upper").get("Value") == "25000"
    assert root.find("config/Whole_Prt/Record/Main/Time").get("Value") == "30000"
    st = _steps(root)
    assert [s.get("Step_Type") for s in st] == ["4", "2", "4", "1", "4", "5", "2", "4", "1", "4", "5", "6"]
    first = st[1].find("Limit/Main")
    assert first.find("Curr").get("Value") == "0.045" and first.find("Rate").get("Value") == "0.1"
    assert first.find("Stop_Volt").get("Value") == "100"                      # 0.01 V，单位 0.1 mV
    assert st[3].find("Limit/Main/Stop_Volt").get("Value") == "20000"
    assert st[5].find("Limit/Other/Start_Step").get("Value") == "2"
    assert st[5].find("Limit/Other/Cycle_Count").get("Value") == "3"
    assert st[10].find("Limit/Other/Cycle_Count").get("Value") == "100"
    assert st[0].find("Limit/Main/Time").get("Value") == "180000"
    assert root.find("config/User_Info") is None                              # 没有跳转就不写变量表
    assert "1C = 0.4464 mA" in g.summary and "化成 0.1C × 3 圈 + 循环 0.5C × 100 圈" in g.summary


def test_charge_first_order_and_rate_program():
    g = battery.generate(BatteryParams(program="rate", first="charge", v_low=3.0, v_high=4.3, mass_mg=3,
                                       spec_cap=160, rates=[0.1, 1, 5], per_rate=2), "neware")
    st = _steps(_xml(g.data))
    assert len(st) == 1 + 4 * 5 + 1
    assert [s.get("Step_Type") for s in st[1:6]] == ["1", "4", "2", "4", "5"]   # 先充电
    assert st[16].find("Limit/Main/Curr").get("Value") == "0.048"              # 回到 0.1C
    assert "0.1 → 1 → 5 → 0.1 C" in g.summary
    g2 = battery.generate(BatteryParams(program="rate", mass_mg=3, spec_cap=160, rates=[0.1, 1],
                                        back_to_first=False), "neware")
    assert len(_steps(_xml(g2.data))) == 1 + 2 * 5 + 1


def test_neware_gitt_uses_jumps_not_stop_voltage():
    g = battery.generate(BatteryParams(program="gitt", mass_mg=1.2, spec_cap=372, pulse_s=1800,
                                       relax_s=7200), "neware")
    root = _xml(g.data)
    st = _steps(root)
    pulse1, pulse2 = st[6], st[10]
    assert pulse1.get("Step_Type") == "2" and pulse2.get("Step_Type") == "1"
    for p, cmp, value, goto in ((pulse1, "6", "100", "10"), (pulse2, "4", "20000", "14")):
        assert p.find("Limit/Main/Time").get("Value") == "1800000"
        assert p.find("Limit/Main/Stop_Volt") is None                           # 只靠跳转到截止电压
        c = p.find("Limit/Other/Cnd1")
        assert (c.get("CmpType"), c.get("Value"), c.get("Jump_Line")) == (cmp, value, goto)
    assert st[8].find("Limit/Other/Cycle_Count").get("Value") == str(battery.GITT_MAX_PULSES)
    assert st[13].get("Step_Type") == "6"
    assert root.find("config/User_Info").get("Count") == str(len(neware_xml.USER_VARS))
    assert "每个方向约 20 个脉冲" in g.summary
    one = battery.generate(BatteryParams(program="gitt", mass_mg=1.2, spec_cap=372, gitt_both=False), "neware")
    st1 = _steps(_xml(one.data))
    assert len(st1) == 10 and st1[6].find("Limit/Other/Cnd1").get("Jump_Line") == "10"


def test_land_json_rate_program():
    g = battery.generate(BatteryParams(program="cycle", name="样品A", form_cycles=2, cycle_count=50,
                                       record_s=60), "land")
    assert g.ext == ".json"
    d = json.loads(g.data.decode("utf-8"))
    assert d["GeneralAttribute"]["SpiName"] == "样品A"
    assert [s["StepMode"] for s in d["RealStep"]] == [112, 117, 112, 118, 112, 117, 112, 118, 112]
    assert [s["StepNo"] for s in d["RealStep"]] == [1, 2, 3, 4, 5, 7, 8, 9, 10]
    assert [(c["StepNo"], c["nParam1"], c["nParam2"]) for c in d["OtherStep"]] == [(6, 2, 2), (11, 50, 7)]
    dchg = d["RealStep"][1]
    assert dchg["MainParam1"] == 0.1 and dchg["EndCond"][0][0]["CompSymbol"] == 0 and dchg["EndCond"][0][0]["Value"] == 0.01
    assert d["RealStep"][3]["EndCond"][0][0]["CompSymbol"] == 1
    assert dchg["LogCond"]["DltTime"] == 60.0
    v = next(x for x in d["GlobalConfig"] if x["GlobalConfigType"] == 2)
    assert (v["bParam1"], v["fParam1"], v["bParam2"], v["fParam2"]) == (True, -0.49, True, 2.5)
    assert g.data.startswith(b'{"GeneralAttribute"')                          # 紧凑格式，和 LANDProc 导出一样


@pytest.mark.parametrize("params, inst, msg", [
    (dict(v_low=2.0, v_high=1.0), "land", "下限要小于上限"),
    (dict(), "neware", "质量和标称比容量都要填"),
    (dict(program="gitt"), "land", "蓝电暂不支持生成 GITT"),
    (dict(program="rate", rates=[]), "land", "至少要有一个倍率"),
    (dict(protect_low=0.1), "land", "保护电压"),
    (dict(program="cycle", cycle_count=0), "land", "循环圈数要大于 0"),
    (dict(mass_mg=1.0, spec_cap=float("inf")), "neware", "标称比容量要填有限的数字"),
    (dict(mass_mg=float("nan"), spec_cap=372), "neware", "活性物质质量要填有限的数字"),
    (dict(protect_low=float("nan")), "land", "保护电压下限要填有限的数字"),
    (dict(program="gitt", mass_mg=1, spec_cap=372, pulse_rate=0.01, pulse_s=60), "neware", "超过脉冲循环的上限"),
])
def test_validation(params, inst, msg):
    with pytest.raises(SpecError, match=msg):
        battery.generate(BatteryParams(**params), inst)


def test_tiny_current_and_gb2312():
    g = battery.generate(BatteryParams(mass_mg=0.3, spec_cap=372), "neware")
    assert any("按 3 位小数写成" in w for w in g.warnings)                     # 0.01116 mA → 0.011 mA
    with pytest.raises(SpecError, match="电流算出来是"):
        battery.generate(BatteryParams(mass_mg=0.01, spec_cap=100, form_rate=0.1), "neware")
    with pytest.raises(SpecError, match="GB2312"):
        battery.generate(BatteryParams(mass_mg=1, spec_cap=372, name="\u2603"), "neware")


def test_neware_xml_is_deterministic_with_fixed_date():
    spec = battery.build_spec(BatteryParams(mass_mg=1, spec_cap=372), "neware")
    kw = dict(now=dt.datetime(2026, 12, 16, 9, 0, 0), guid="00000000-0000-0000-0000-000000000000")
    a, b = neware_xml.generate(spec, **kw), neware_xml.generate(spec, **kw)
    assert a == b and b'date="20261216090000"' in a and b"\r\n" in a


def test_land_rejects_jumps_and_two_end_conditions():
    steps = [{"type": "rate_dchg", "rate": 0.1, "time": 60, "stop_v": 0.01}]
    with pytest.raises(SpecError, match="有且只有一个结束条件"):
        land_json.gen_json({"steps": steps})
    steps = [{"type": "rate_dchg", "rate": 0.1, "time": 60, "jumps": [{"if": "V < 1", "goto": 1}]}]
    with pytest.raises(SpecError, match="跳转"):
        land_json.gen_json({"steps": steps})


def test_long_cycling_preview_does_not_mention_jumps():
    g = battery.generate(BatteryParams(program="cycle", mass_mg=1, spec_cap=372, cycle_count=1500), "neware")
    assert g.rows[10][4] == "第 7–10 步共做 1500 遍"
    gitt = battery.generate(BatteryParams(program="gitt", mass_mg=1, spec_cap=372), "neware")
    assert "直到跳转条件满足" in gitt.rows[8][4]


# ------------------------------------------------------------------ 充、放电不同倍率
def _neware_rates(g):
    """[(工步类型, 倍率, 电流)]，只看充放电工步。2 = 恒流放电，1 = 恒流充电。"""
    return [(s.get("Step_Type"), s.find("Limit/Main/Rate").get("Value"), s.find("Limit/Main/Curr").get("Value"))
            for s in _steps(_xml(g.data)) if s.get("Step_Type") in ("1", "2")]


def test_split_rates_cycle_neware_and_land():
    kw = dict(program="cycle", mass_mg=10, spec_cap=100, form_rate=0.1, cycle_rate=1.0,
              split_rates=True, form_rate_chg=0.05, cycle_rate_chg=0.2, form_cycles=2, cycle_count=50)
    g = battery.generate(BatteryParams(**kw), "neware")
    assert _neware_rates(g) == [("2", "0.1", "0.1"), ("1", "0.05", "0.05"), ("2", "1", "1"), ("1", "0.2", "0.2")]
    assert "化成 充 0.05C / 放 0.1C × 2 圈 + 循环 充 0.2C / 放 1C × 50 圈" in g.summary
    # 先充电的电池：顺序换过来，倍率仍跟着方向走
    g = battery.generate(BatteryParams(**kw, first="charge", v_low=3.0, v_high=4.3), "neware")
    assert _neware_rates(g) == [("1", "0.05", "0.05"), ("2", "0.1", "0.1"), ("1", "0.2", "0.2"), ("2", "1", "1")]
    d = json.loads(battery.generate(BatteryParams(**kw), "land").data)
    assert [(s["StepMode"], s["MainParam1"]) for s in d["RealStep"] if s["StepMode"] != 112] == \
           [(117, 0.1), (118, 0.05), (117, 1.0), (118, 0.2)]
    h = 180 / 3600 + 2 * (10 + 20 + 20 / 3600) + 50 * (1 + 5 + 20 / 3600)
    assert g.hours == pytest.approx(h)


def test_split_rates_rate_program():
    base = dict(program="rate", mass_mg=10, spec_cap=100, per_rate=3, split_rates=True)
    # 固定 0.2C 充、放电倍率变化，最后回到第一段
    g = battery.generate(BatteryParams(**base, rates=[0.2, 1, 5], rates_chg=[0.2]), "neware")
    assert [r for _, r, _ in _neware_rates(g)] == ["0.2", "0.2", "1", "0.2", "5", "0.2", "0.2", "0.2"]
    assert "0.2C → 充 0.2C / 放 1C → 充 0.2C / 放 5C → 0.2C，各 3 圈" in g.summary
    # 固定放电、充电倍率变化；一一对应
    p = BatteryParams(**base, rates=[0.5], rates_chg=[0.5, 1], back_to_first=False)
    assert p.rate_pairs() == [(0.5, 0.5), (0.5, 1)]
    assert BatteryParams(**base, rates=[1, 2], rates_chg=[3, 4]).rate_pairs() == [(1, 3), (2, 4), (1, 3)]
    with pytest.raises(SpecError, match="个数要一样"):
        battery.generate(BatteryParams(**base, rates=[1, 2, 3], rates_chg=[1, 2]), "neware")
    with pytest.raises(SpecError, match="充电倍率"):
        battery.generate(BatteryParams(**base, rates=[1, 2], rates_chg=[]), "neware")


@pytest.mark.parametrize("inst", ["neware", "land"])
@pytest.mark.parametrize("prog", ["cycle", "rate"])
def test_unified_rate_is_default_and_ignores_charge_values(inst, prog):
    kw = dict(program=prog, mass_mg=10, spec_cap=100)
    a = battery.build_spec(BatteryParams(**kw), inst)
    b = battery.build_spec(BatteryParams(**kw, form_rate_chg=9, cycle_rate_chg=9, rates_chg=[9]), inst)
    c = battery.build_spec(BatteryParams(**kw, split_rates=True), inst)          # 两边填得一样
    assert a == b == c
    assert not BatteryParams().split_rates


def test_gitt_ignores_split_rates():
    kw = dict(program="gitt", mass_mg=1.2, spec_cap=372)
    assert battery.build_spec(BatteryParams(**kw), "neware") == \
           battery.build_spec(BatteryParams(**kw, split_rates=True, form_rate_chg=5), "neware")
