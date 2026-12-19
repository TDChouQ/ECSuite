# -*- coding: utf-8 -*-
"""
电池测试程序（蓝电 / 新威）：按参数生成常用的三种程序。

- 化成 + 循环：化成倍率 × 圈数，再循环倍率 × 圈数；
- 倍率：几个倍率各若干圈，可以最后回到第一个倍率；
- GITT：先化成，再一个方向的恒流脉冲 + 弛豫直到截止电压，然后（可选）反方向同样做一遍。只支持新威：
  脉冲要靠电压跳转条件跳出，蓝电方案的跳转条件还没有样例。脉冲工步只设时长，不设截止电压，
  到截止电压由跳转（≤ / ≥）跳出：截止电压和跳转写同一个值时，要是截止电压先生效，这一步正常结束，
  接着弛豫、再回到脉冲，会一直空转到循环次数用完。

充、放电默认用同一个倍率；split_rates 打开时（化成 + 循环、倍率两种程序）充电另用 *_chg 那一组倍率，
原来的 form_rate / cycle_rate / rates 就只管放电。倍率程序里一边只填一个数，表示这一边固定用这个倍率。

负极半电池先放电（嵌锂）；正极半电池、全电池先充电。新威按 质量 × 标称比容量 × 倍率 算出电流写进文件；
蓝电用倍率工步，电流在启动通道时按填写的质量和比容量换算，所以生成蓝电方案不需要质量。
工步的写法和 battery-test-methods skill 的示例程序一致（examples/neware_*.yaml、land_formation_cycle.yaml）。
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Optional

from . import land_json, neware_xml
from .neware_xml import SpecError, num, one_c_mA, step_current_mA

PROGRAMS = {"cycle": "化成 + 循环", "rate": "倍率", "gitt": "GITT"}
FIRST_LABELS = {"discharge": "负极半电池（先放电）", "charge": "正极半电池 / 全电池（先充电）"}
INSTRUMENT_OUTPUT = {"neware": "新威 BTS 工步文件 .xml", "land": "蓝电 LANDProc 方案 .json"}
GITT_MAX_PULSES = 1000          # 脉冲循环的次数上限：足够大，靠电压跳转结束


@dataclass
class BatteryParams:
    program: str = "cycle"                 # cycle / rate / gitt
    first: str = "discharge"               # discharge：先放电；charge：先充电
    v_low: float = 0.01
    v_high: float = 2.0
    mass_mg: Optional[float] = None        # 活性物质质量（新威必填）
    spec_cap: Optional[float] = None       # 标称比容量 mAh/g（新威必填）
    name: str = ""                         # 新威：条码；蓝电：方案名
    record_s: float = 30.0                 # 记录间隔
    protect_low: Optional[float] = None    # 保护电压，不填时取 下限 − 0.5 V、上限 + 0.5 V
    protect_high: Optional[float] = None
    rest_start_s: float = 180.0            # 开始前静置
    rest_s: float = 10.0                   # 充、放之间的静置
    form_rate: float = 0.1
    form_cycles: int = 3
    cycle_rate: float = 0.5
    cycle_count: int = 100
    rates: list = field(default_factory=lambda: [0.1, 0.2, 0.5, 1.0, 2.0])
    per_rate: int = 5
    back_to_first: bool = True
    gitt_form_cycles: int = 1              # GITT 前的化成圈数（用化成倍率）
    pulse_rate: float = 0.1
    pulse_s: float = 1800.0
    relax_s: float = 7200.0
    gitt_both: bool = True                 # 两个方向都测
    split_rates: bool = False              # 充、放电用不同倍率（GITT 不用）
    form_rate_chg: float = 0.1
    cycle_rate_chg: float = 0.5
    rates_chg: list = field(default_factory=lambda: [0.1, 0.2, 0.5, 1.0, 2.0])

    def split(self) -> bool:
        return bool(self.split_rates) and self.program != "gitt"

    def form_pair(self) -> tuple[float, float]:
        """化成的 (放电倍率, 充电倍率)。"""
        return self.form_rate, (self.form_rate_chg if self.split() else self.form_rate)

    def cycle_pair(self) -> tuple[float, float]:
        return self.cycle_rate, (self.cycle_rate_chg if self.split() else self.cycle_rate)

    def rate_pairs(self) -> list[tuple[float, float]]:
        """倍率程序每一段的 (放电倍率, 充电倍率)，含最后回到第一段。个数对不上时抛 SpecError。"""
        d, c = list(self.rates), list(self.rates_chg if self.split() else self.rates)
        if len(d) != len(c):
            if len(d) == 1:
                d *= len(c)
            elif len(c) == 1:
                c *= len(d)
            else:
                raise SpecError(f"放电倍率有 {len(d)} 个、充电倍率有 {len(c)} 个，个数要一样；"
                                f"某一边只填一个数时，表示这一边固定用这个倍率")
        pairs = list(zip(d, c))
        return pairs + pairs[:1] if self.back_to_first and len(pairs) > 1 else pairs

    def protect(self) -> tuple[float, float]:
        lo = self.protect_low if self.protect_low is not None else round(self.v_low - 0.5, 4)
        up = self.protect_high if self.protect_high is not None else round(self.v_high + 0.5, 4)
        return lo, up


@dataclass
class BatteryProgram:
    spec: dict
    data: bytes
    ext: str
    rows: list          # 预览表：(步号, 工步, 电流 / 倍率, 结束条件, 说明)
    summary: str
    warnings: list
    hours: Optional[float]


def _pos(x, what, errs, integer=False):
    if x is None or not math.isfinite(float(x)) or float(x) <= 0:
        errs.append(f"{what}要大于 0")
    elif integer and int(x) != x:
        errs.append(f"{what}要是整数")


def validate(p: BatteryParams, instrument: str) -> list[str]:
    errs: list[str] = []
    if p.program not in PROGRAMS:
        errs.append(f"不认识的程序类型 {p.program!r}")
    if not (math.isfinite(p.v_low) and math.isfinite(p.v_high)) or p.v_low >= p.v_high:
        errs.append("电压窗口的下限要小于上限")
    for v, what in ((p.mass_mg, "活性物质质量"), (p.spec_cap, "标称比容量"),
                    (p.protect_low, "保护电压下限"), (p.protect_high, "保护电压上限")):
        if v is not None and not math.isfinite(float(v)):
            errs.append(f"{what}要填有限的数字")
    if errs:
        return errs
    lo, up = p.protect()
    if lo >= p.v_low or up <= p.v_high:
        errs.append(f"保护电压 {num(lo)}–{num(up)} V 要把电压窗口 {num(p.v_low)}–{num(p.v_high)} V 包在里面")
    if instrument == "neware":
        if not p.mass_mg or p.mass_mg <= 0 or not p.spec_cap or p.spec_cap <= 0:
            errs.append("新威程序按 质量 × 标称比容量 × 倍率 算电流，活性物质质量和标称比容量都要填")
    _pos(p.record_s, "记录间隔", errs)
    _pos(p.rest_start_s, "开始静置时间", errs)
    _pos(p.rest_s, "充放之间的静置时间", errs)
    if p.program == "cycle":
        if p.form_cycles < 0 or int(p.form_cycles) != p.form_cycles:
            errs.append("化成圈数要是 0 或正整数")
        sides = ("放电", "充电") if p.split() else ("",)
        if p.form_cycles:
            for r, side in zip(p.form_pair(), sides):
                _pos(r, f"化成{side}倍率", errs)
        for r, side in zip(p.cycle_pair(), sides):
            _pos(r, f"循环{side}倍率", errs)
        _pos(p.cycle_count, "循环圈数", errs, integer=True)
    elif p.program == "rate":
        for rates, side in ((p.rates, "放电"), (p.rates_chg, "充电")) if p.split() else ((p.rates, ""),):
            if not rates:
                errs.append(f"至少要有一个{side}倍率")
            for r in rates:
                _pos(r, f"{side}倍率 {r}", errs)
        if not errs:
            try:
                p.rate_pairs()
            except SpecError as e:
                errs.append(str(e))
        _pos(p.per_rate, "每个倍率的圈数", errs, integer=True)
    elif p.program == "gitt":
        if instrument == "land":
            errs.append("蓝电暂不支持生成 GITT 程序：脉冲要靠电压跳转条件跳出，蓝电方案的跳转条件还没有样例验证。"
                        "请在 LANDProc 里手动编写，或改用新威。")
        if p.gitt_form_cycles < 0 or int(p.gitt_form_cycles) != p.gitt_form_cycles:
            errs.append("GITT 前的化成圈数要是 0 或正整数")
        if p.gitt_form_cycles:
            _pos(p.form_rate, "化成倍率", errs)
        _pos(p.pulse_rate, "脉冲倍率", errs)
        _pos(p.pulse_s, "脉冲时长", errs)
        _pos(p.relax_s, "弛豫时长", errs)
        if p.pulse_rate > 0 and p.pulse_s > 0 and gitt_pulse_count(p) > GITT_MAX_PULSES:
            errs.append(f"每个方向约要 {gitt_pulse_count(p)} 个脉冲，超过脉冲循环的上限 {GITT_MAX_PULSES} 次："
                        f"加大脉冲倍率或加长脉冲时长")
    return errs


# ---------------------------------------------------------------- 工步
def _kinds(p: BatteryParams, instrument: str):
    """(先做的半圈, 后做的半圈)：每个是 (工步类型, 截止电压, 中文名)。"""
    pre = "cc_" if instrument == "neware" else "rate_"
    dchg = (pre + "dchg", p.v_low, "放电")
    chg = (pre + "chg", p.v_high, "充电")
    return (dchg, chg) if p.first == "discharge" else (chg, dchg)


def _block(p, instrument, label, pair, count):
    """一段循环。pair：(放电倍率, 充电倍率)。"""
    (t1, v1, _), (t2, v2, _) = _kinds(p, instrument)
    r1, r2 = (pair[0] if t.endswith("dchg") else pair[1] for t in (t1, t2))
    return [
        {"type": t1, "rate": r1, "stop_v": v1, "label": label},
        {"type": "rest", "time": p.rest_s},
        {"type": t2, "rate": r2, "stop_v": v2},
        {"type": "rest", "time": p.rest_s},
        {"type": "cycle", "from": label, "count": int(count)},
    ]


def build_steps(p: BatteryParams, instrument: str) -> list[dict]:
    steps = [{"type": "rest", "time": p.rest_start_s}]
    if p.program == "cycle":
        if p.form_cycles:
            steps += _block(p, instrument, "form", p.form_pair(), p.form_cycles)
        steps += _block(p, instrument, "cyc", p.cycle_pair(), p.cycle_count)
    elif p.program == "rate":
        for k, pair in enumerate(p.rate_pairs()):
            steps += _block(p, instrument, f"r{k}", pair, p.per_rate)
    else:
        if p.gitt_form_cycles:
            steps += _block(p, instrument, "form", p.form_pair(), p.gitt_form_cycles)
        (t1, v1, _), (t2, v2, _) = _kinds(p, instrument)
        op = lambda t: "<=" if t.endswith("dchg") else ">="        # noqa: E731
        nxt = "half2" if p.gitt_both else "done"
        steps += [
            {"type": t1, "rate": p.pulse_rate, "time": p.pulse_s, "label": "p1",
             "jumps": [{"if": f"V {op(t1)} {num(v1)}", "goto": nxt}]},
            {"type": "rest", "time": p.relax_s},
            {"type": "cycle", "from": "p1", "count": GITT_MAX_PULSES},
        ]
        if p.gitt_both:
            steps += [
                {"type": "rest", "time": p.relax_s, "label": "half2"},
                {"type": t2, "rate": p.pulse_rate, "time": p.pulse_s, "label": "p2",
                 "jumps": [{"if": f"V {op(t2)} {num(v2)}", "goto": "done"}]},
                {"type": "rest", "time": p.relax_s},
                {"type": "cycle", "from": "p2", "count": GITT_MAX_PULSES},
            ]
    if instrument == "neware":
        steps.append({"type": "end", "label": "done"})
    return steps


def build_spec(p: BatteryParams, instrument: str) -> dict:
    lo, up = p.protect()
    spec = {"record_interval": p.record_s, "protect": {"v_lower": lo, "v_upper": up},
            "steps": build_steps(p, instrument)}
    if instrument == "neware":
        spec.update(creator="ECSuite", barcode=p.name, mass_mg=p.mass_mg, specific_capacity=p.spec_cap)
    else:
        spec["name"] = p.name or "未命名"
    return spec


# ---------------------------------------------------------------- 预览、估算
def human_time(s: float) -> str:
    if s >= 3600 and abs(s / 3600 - round(s / 3600, 2)) < 1e-9:
        return num(s / 3600, 2) + " h"
    if s >= 60 and abs(s / 60 - round(s / 60, 2)) < 1e-9:
        return num(s / 60, 2) + " min"
    return num(s, 3) + " s"


STEP_NAMES = {"rest": "静置", "cc_chg": "恒流充电", "cc_dchg": "恒流放电", "rate_chg": "倍率充电",
              "rate_dchg": "倍率放电", "cycle": "循环", "end": "结束"}


def preview_rows(spec: dict, instrument: str) -> list[tuple]:
    steps = spec["steps"]
    c1 = one_c_mA(spec.get("mass_mg"), spec.get("specific_capacity"))
    rows = []
    for i, s in enumerate(steps, 1):
        t = s["type"]
        amount, end, note = "", "", ""
        if t in ("cc_chg", "cc_dchg", "rate_chg", "rate_dchg"):
            amount = f"{num(s['rate'])}C"
            if instrument == "neware" and c1:
                amount += f"（{num(step_current_mA(s['rate'], c1), 3)} mA）"
            conds = []
            if s.get("time") is not None:
                conds.append(f"时长 {human_time(s['time'])}")
            if s.get("stop_v") is not None:
                conds.append(f"{'≤' if t.endswith('dchg') else '≥'} {num(s['stop_v'])} V")
            end = "，".join(conds) + ("（先到为准）" if len(conds) > 1 else "")
            for j in s.get("jumps") or []:
                cond = j["if"].replace("V", "电压", 1).replace("<=", "≤").replace(">=", "≥")
                note = f"{cond} V 时跳到第 {neware_xml.resolve(steps, j['goto'], '')} 步"
        elif t == "rest":
            end = f"时长 {human_time(s['time'])}"
        elif t == "cycle":
            frm = neware_xml.resolve(steps, s["from"], "")
            if any(x.get("jumps") for x in steps[frm - 1:i - 1]):
                note = f"第 {frm}–{i - 1} 步反复做，直到跳转条件满足（最多 {s['count']} 遍）"
            else:
                note = f"第 {frm}–{i - 1} 步共做 {s['count']} 遍"
        rows.append((i, STEP_NAMES.get(t, t), amount, end, note))
    return rows


def estimate_hours(p: BatteryParams) -> Optional[float]:
    """按标称容量全部充放估算的总时长（小时）；实际容量低于标称时会更短。"""
    def cycles(pair, n):
        return n * (1.0 / pair[0] + 1.0 / pair[1] + 2 * p.rest_s / 3600.0)
    h = p.rest_start_s / 3600.0
    if p.program == "cycle":
        h += (cycles(p.form_pair(), p.form_cycles) if p.form_cycles else 0) + cycles(p.cycle_pair(), p.cycle_count)
    elif p.program == "rate":
        h += sum(cycles(pair, p.per_rate) for pair in p.rate_pairs())
    else:
        if p.gitt_form_cycles:
            h += cycles(p.form_pair(), p.gitt_form_cycles)
        n = math.ceil(1.0 / (p.pulse_rate * p.pulse_s / 3600.0))
        h += (2 if p.gitt_both else 1) * n * (p.pulse_s + p.relax_s) / 3600.0
    return h


def gitt_pulse_count(p: BatteryParams) -> int:
    """每个方向大约需要的脉冲数（按标称容量）。"""
    return math.ceil(1.0 / (p.pulse_rate * p.pulse_s / 3600.0))


def pair_text(pair) -> str:
    """(放电倍率, 充电倍率) → “0.5C” 或 “充 0.2C / 放 1C”。"""
    d, c = pair
    return f"{num(d)}C" if d == c else f"充 {num(c)}C / 放 {num(d)}C"


def summary_text(p: BatteryParams, instrument: str, n_steps: int) -> str:
    if p.program == "cycle":
        what = (f"化成 {pair_text(p.form_pair())} × {p.form_cycles} 圈 + " if p.form_cycles else "") + \
               f"循环 {pair_text(p.cycle_pair())} × {p.cycle_count} 圈"
    elif p.program == "rate":
        pairs = p.rate_pairs()
        if all(d == c for d, c in pairs):
            what = f"倍率 {' → '.join(num(d) for d, _ in pairs)} C，各 {p.per_rate} 圈"
        else:
            what = f"倍率 {' → '.join(pair_text(x) for x in pairs)}，各 {p.per_rate} 圈"
    else:
        what = (f"化成 {num(p.form_rate)}C × {p.gitt_form_cycles} 圈，" if p.gitt_form_cycles else "") + \
               f"脉冲 {num(p.pulse_rate)}C × {human_time(p.pulse_s)} + 弛豫 {human_time(p.relax_s)}，" \
               f"每个方向约 {gitt_pulse_count(p)} 个脉冲" + ("，两个方向" if p.gitt_both else "")
    text = f"共 {n_steps} 步：{what}"
    if instrument == "neware":
        text += f"；1C = {num(one_c_mA(p.mass_mg, p.spec_cap), 4)} mA"
    h = estimate_hours(p)
    if h:
        text += f"；按标称容量估算约 {num(h / 24, 1)} 天" if h >= 48 else f"；按标称容量估算约 {num(h, 1)} h"
    return text


def generate(p: BatteryParams, instrument: str) -> BatteryProgram:
    """参数 → 文件。参数不对时抛 SpecError（多条原因用换行隔开）。"""
    errs = validate(p, instrument)
    if errs:
        raise SpecError("\n".join(errs))
    spec = build_spec(p, instrument)
    warns: list[str] = []
    if instrument == "neware":
        data, ext = neware_xml.generate(spec, warns), ".xml"
        c1 = one_c_mA(p.mass_mg, p.spec_cap)
        used = sorted({s["rate"] for s in spec["steps"] if "rate" in s})
        for r in used:
            cur = step_current_mA(r, c1)
            if abs(cur - r * c1) > 0.01 * r * c1:
                warns.append(f"{num(r)}C 的电流 {num(r * c1, 5)} mA 按 3 位小数写成 {num(cur, 3)} mA，"
                             f"实际约 {num(cur / c1, 3)}C（质量小时会这样）。")
    else:
        data, ext = land_json.generate(spec, warns), ".json"
    if p.program == "gitt":
        warns.append("GITT 的脉冲只设时长，到截止电压由跳转条件跳出；导入 BTS 后请核对两个脉冲工步的跳转设置。")
    return BatteryProgram(spec=spec, data=data, ext=ext, rows=preview_rows(spec, instrument),
                          summary=summary_text(p, instrument, len(spec["steps"])), warnings=warns,
                          hours=estimate_hours(p))
