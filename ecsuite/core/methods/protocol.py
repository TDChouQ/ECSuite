# -*- coding: utf-8 -*-
"""
原位 EIS 与多扫速 CV 实验流程的数据模型、步骤生成与参数校验（与具体仪器无关）。

电池类型与方向规则：
- CATHODE（正极半电池）：先充后放；化成 充→上限 后 放→下限；步进 先充电(递增) 后放电(递减)；CV 从下限起扫 pn=p
- ANODE（负极半电池）：  先放后充；化成 放→下限 后 充→上限；步进 先放电(递减) 后充电(递增)；CV 从上限起扫 pn=n
- FULL（全电池）：      与正极半电池相同
"""
from dataclasses import dataclass, field
from decimal import Decimal
from enum import Enum
import math
import re
from typing import Optional


class CellType(str, Enum):
    CATHODE = "cathode"  # 正极半电池
    ANODE = "anode"      # 负极半电池
    FULL = "full"        # 全电池


DEFAULT_CV_RATES_CYCLES: tuple[tuple[float, int], ...] = (
    (1e-4, 3),
    (2e-4, 2),
    (4e-4, 2),
    (6e-4, 2),
    (8e-4, 2),
    (1e-3, 2),
)


def fmt_num(x: float) -> str:
    """
    紧凑数值格式化：无多余尾随零，绝对值 >= 1e-6 时不使用科学计数法。
    示例：0.000045 -> "0.000045"，4.5 -> "4.5"，100000.0 -> "100000"，5e-7 -> "5e-7"。
    """
    if x == 0:
        return "0"
    ax = abs(x)
    if ax < 1e-6:
        s = f"{x:.12g}"
        return re.sub(r"e([+-])0+(\d)", r"e\1\2", s)
    d = Decimal(f"{x:.12g}")
    s = format(d.normalize(), "f")
    if "." in s:
        s = s.rstrip("0").rstrip(".")
    return "0" if s in ("-0", "") else s


def format_rate_mv(v_v_per_s: float) -> str:
    """将扫速（V/s）转为 mV/s 标签，小数点用 p 表示（0.0001 -> '0p1'，0.001 -> '1'）。"""
    return fmt_num(v_v_per_s * 1000.0).replace(".", "p")


def _voltage_mv(v: float) -> int:
    return int(round(float(v) * 1000.0))


def make_points(a: float, b: float, step: float) -> list[float]:
    """
    生成从 a 朝向 b 的含端点电压取点列表（步长取 abs(step)）。
    使用 Decimal 避免浮点累加误差。
    """
    if not (math.isfinite(a) and math.isfinite(b) and math.isfinite(step)):
        raise ValueError("起点、终点和步长必须为有限数值。")
    if step <= 0:
        raise ValueError("步长必须大于 0。")

    da = Decimal(str(a))
    db = Decimal(str(b))
    ds = Decimal(str(abs(step)))
    if da == db:
        return [float(da)]

    delta = ds if db > da else -ds
    pts: list[float] = []
    cur = da
    if delta > 0:
        while cur <= db:
            pts.append(float(cur))
            cur += delta
    else:
        while cur >= db:
            pts.append(float(cur))
            cur += delta

    if not pts or abs(pts[-1] - float(db)) > 1e-12:
        pts.append(float(db))
    return pts


@dataclass
class InsituParams:
    cell_type: CellType
    upper: float
    lower: float
    current: float                               # 恒流电流（A，正值）
    charge_points: list[float] = field(default_factory=list)
    discharge_points: list[float] = field(default_factory=list)
    do_formation: bool = True
    formation_eis: str = "ocp"                   # "ocp" | "cutoff"
    n_ocp_eis: int = 1
    f_high: float = 1e5
    f_low: float = 0.1
    amp: float = 0.005                           # 交流振幅（V）
    pts_per_decade: int = 10
    qt: float = 0                                # EIS 前静置/延迟时间（s）
    cp_time_limit: float = 100000                # 单步恒流最大时间（s）
    cp_interval: float = 10                      # 恒流采样间隔（s）
    capacity_mah: Optional[float] = None         # 可选：电池容量（mAh），用于预估恒流时间
    folder: str = r"C:\chi\data"

    def __post_init__(self):
        if not isinstance(self.cell_type, CellType):
            self.cell_type = CellType(self.cell_type)
        self.charge_points = list(self.charge_points)
        self.discharge_points = list(self.discharge_points)


@dataclass
class CVParams:
    cell_type: CellType
    upper: float
    lower: float
    start: Optional[float] = None
    end: Optional[float] = None
    rates_cycles: list[tuple[float, int]] = field(
        default_factory=lambda: list(DEFAULT_CV_RATES_CYCLES)
    )
    from_ocp: bool = True
    qt: float = 0
    sample_interval: float = 0.001               # 采样电位间隔（V）
    folder: str = r"C:\chi\data"

    def __post_init__(self):
        if not isinstance(self.cell_type, CellType):
            self.cell_type = CellType(self.cell_type)
        if self.start is None:
            self.start = self.upper if self.cell_type == CellType.ANODE else self.lower
        if self.end is None:
            self.end = self.lower if self.cell_type == CellType.ANODE else self.upper
        self.rates_cycles = [(float(v), int(c)) for v, c in self.rates_cycles]


@dataclass
class Step:
    n: int
    kind: str                                    # "eis" | "cp" | "lsv" | "cv"
    direction: Optional[str]                     # "C" | "D" | None
    target: Optional[float]                      # 目标电位（V），OCP 为 None
    tag: str
    filename: str
    phase: str = ""                              # "formation" | "step1" | "step2" | "cv"
    extra: dict = field(default_factory=dict)


def estimate_max_cp_time(capacity_mah: float, current_a: float) -> float:
    """根据容量（mAh）和电流（A）估算完整半圈恒流所需时间（s）：capacity * 3.6 / current。"""
    return float(capacity_mah) * 3.6 / float(current_a)


def insitu_warnings(p: InsituParams) -> list[str]:
    """返回原位 EIS 参数的非阻断提示（如预估恒流时间超过 cp_time_limit）。"""
    warns: list[str] = []
    if p.capacity_mah is not None and p.capacity_mah > 0 and p.current > 0:
        est = estimate_max_cp_time(p.capacity_mah, p.current)
        if est > p.cp_time_limit:
            warns.append(
                f"按容量 {fmt_num(p.capacity_mah)} mAh、电流 {fmt_num(p.current)} A 估算，"
                f"单段完整充放电约需 {est:.0f} s，超过恒流时间上限 {fmt_num(p.cp_time_limit)} s，"
                f"可能导致化成或步进提前截止。"
            )
    return warns


def validate_insitu(p: InsituParams, warnings: Optional[list[str]] = None) -> list[str]:
    """校验原位 EIS 通用参数，返回中文错误信息列表（空列表表示通过）。"""
    errors: list[str] = []

    if p.upper <= p.lower:
        errors.append(f"上限电位（{p.upper} V）必须大于下限电位（{p.lower} V）。")
    if p.current <= 0:
        errors.append(f"恒流电流（{p.current} A）必须大于 0。")
    if p.f_low <= 0 or p.f_high <= 0 or p.f_high <= p.f_low:
        errors.append(f"频率范围无效：高频（{p.f_high} Hz）必须大于低频（{p.f_low} Hz）且均大于 0。")
    if p.amp <= 0:
        errors.append(f"交流振幅（{p.amp} V）必须大于 0。")
    if p.pts_per_decade < 1:
        errors.append(f"每十倍频点数（{p.pts_per_decade}）必须 >= 1。")
    if p.qt < 0:
        errors.append(f"静置/延迟时间（{p.qt} s）不能为负数。")
    if p.cp_time_limit <= 0:
        errors.append(f"恒流时间上限（{p.cp_time_limit} s）必须大于 0。")
    if p.cp_interval <= 0:
        errors.append(f"恒流采样间隔（{p.cp_interval} s）必须大于 0。")
    if p.n_ocp_eis < 0:
        errors.append(f"初始 OCP EIS 次数（{p.n_ocp_eis}）不能为负数。")
    if p.formation_eis not in ("ocp", "cutoff"):
        errors.append(f"化成 EIS 模式无效：{p.formation_eis!r}，仅支持 'ocp' 或 'cutoff'。")

    eps = 1e-9
    for label, pts in (("充电取点", p.charge_points), ("放电取点", p.discharge_points)):
        out = [v for v in pts if v < p.lower - eps or v > p.upper + eps]
        if out:
            errors.append(
                f"{label}超出电位窗口 [{p.lower}, {p.upper}] V：{out}。"
            )

    for i in range(len(p.charge_points) - 1):
        if p.charge_points[i + 1] <= p.charge_points[i]:
            errors.append(
                f"充电取点必须严格递增，位置 {i + 1}→{i + 2} 出现 {p.charge_points[i]} → {p.charge_points[i + 1]} V。"
            )
            break

    for i in range(len(p.discharge_points) - 1):
        if p.discharge_points[i + 1] >= p.discharge_points[i]:
            errors.append(
                f"放电取点必须严格递减，位置 {i + 1}→{i + 2} 出现 {p.discharge_points[i]} → {p.discharge_points[i + 1]} V。"
            )
            break

    if p.capacity_mah is not None and p.capacity_mah <= 0:
        errors.append(f"电池容量（{p.capacity_mah} mAh）必须大于 0。")

    if warnings is not None:
        warnings.extend(insitu_warnings(p))

    return errors


def validate_cv(p: CVParams) -> list[str]:
    """校验多扫速 CV 通用参数，返回中文错误信息列表（空列表表示通过）。"""
    errors: list[str] = []
    eps = 1e-9

    if p.upper <= p.lower:
        errors.append(f"上限电位（{p.upper} V）必须大于下限电位（{p.lower} V）。")
    if p.start < p.lower - eps or p.start > p.upper + eps:
        errors.append(f"起始电位（{p.start} V）超出电位窗口 [{p.lower}, {p.upper}] V。")
    if p.end < p.lower - eps or p.end > p.upper + eps:
        errors.append(f"终止电位（{p.end} V）超出电位窗口 [{p.lower}, {p.upper}] V。")
    if not p.rates_cycles:
        errors.append("扫速与循环次数列表不能为空。")
    for idx, (rate, cycles) in enumerate(p.rates_cycles, start=1):
        if rate <= 0:
            errors.append(f"第 {idx} 组扫速（{rate} V/s）必须大于 0。")
        if cycles < 1:
            errors.append(f"第 {idx} 组循环次数（{cycles}）必须 >= 1。")
    if p.qt < 0:
        errors.append(f"静置时间（{p.qt} s）不能为负数。")
    if p.sample_interval <= 0:
        errors.append(f"电位采样间隔（{p.sample_interval} V）必须大于 0。")

    return errors


def build_insitu_steps(p: InsituParams) -> list[Step]:
    """
    根据电池类型和参数构建原位 EIS 实验步骤序列：
    1. n_ocp_eis 次初始 OCP EIS；
    2. 化成（可选）：按电池类型方向充放电，并根据 formation_eis 决定是在截止电位还是化成后 OCP 测 EIS；
    3. 第一方向步进（每个点：恒流至目标电位 → 在该电位测 EIS）；
    4. 第二方向步进（每个点：恒流至目标电位 → 在该电位测 EIS）。
    """
    steps: list[Step] = []
    n = 1

    def _add_eis(direction: Optional[str], target: Optional[float], tag: str, phase: str):
        nonlocal n
        steps.append(
            Step(
                n=n,
                kind="eis",
                direction=direction,
                target=target,
                tag=tag,
                filename=f"E{n:02d}_{tag}",
                phase=phase,
                extra={
                    "f_high": p.f_high,
                    "f_low": p.f_low,
                    "amp": p.amp,
                    "pts_per_decade": p.pts_per_decade,
                    "qt": p.qt,
                },
            )
        )
        n += 1

    def _add_cp(direction: str, target: float, tag: str, phase: str):
        nonlocal n
        if direction == "C":
            eh, el, pn = target, p.lower, "p"
        else:
            eh, el, pn = p.upper, target, "n"
        steps.append(
            Step(
                n=n,
                kind="cp",
                direction=direction,
                target=target,
                tag=tag,
                filename=f"P{n:02d}_{tag}",
                phase=phase,
                extra={
                    "eh": eh,
                    "el": el,
                    "pn": pn,
                    "current": p.current,
                    "time_limit": p.cp_time_limit,
                    "interval": p.cp_interval,
                },
            )
        )
        n += 1

    # 1. 初始 OCP EIS
    for _ in range(p.n_ocp_eis):
        _add_eis(None, None, "OCP", "formation")

    # 2. 化成
    if p.do_formation:
        if p.cell_type == CellType.ANODE:
            formation_legs = [("D", p.lower), ("C", p.upper)]
        else:
            formation_legs = [("C", p.upper), ("D", p.lower)]

        for d, target_v in formation_legs:
            tag = f"F{d}{_voltage_mv(target_v)}"
            _add_cp(d, target_v, tag, "formation")
            if p.formation_eis == "cutoff":
                _add_eis(d, target_v, tag, "formation")

        if p.formation_eis == "ocp":
            _add_eis(None, None, "OCP", "formation")

    # 3 & 4. 步进充放电 + EIS
    if p.cell_type == CellType.ANODE:
        stepping = [("step1", "D", p.discharge_points), ("step2", "C", p.charge_points)]
    else:
        stepping = [("step1", "C", p.charge_points), ("step2", "D", p.discharge_points)]

    for phase_name, d, pts in stepping:
        for v in pts:
            tag = f"{d}{_voltage_mv(v)}"
            _add_cp(d, v, tag, phase_name)
            _add_eis(d, v, tag, phase_name)

    return steps


def build_cv_steps(p: CVParams) -> list[Step]:
    """
    构建多扫速 CV 实验步骤序列：
    - 若 from_ocp 为 True：先加一条预扫描 LSV（CV00_OCP，OCP → start）；
    - 随后按 rates_cycles 生成各扫速 CV（CV01_0p1, CV02_0p2, ...）。
    """
    steps: list[Step] = []
    if p.cell_type == CellType.ANODE:
        pn = "n"
        direction = "D"
        vertex1, vertex2 = p.upper, p.lower
    else:
        pn = "p"
        direction = "C"
        vertex1, vertex2 = p.lower, p.upper

    if p.from_ocp and p.rates_cycles:
        first_rate = p.rates_cycles[0][0]
        steps.append(
            Step(
                n=0,
                kind="lsv",
                direction=None,
                target=p.start,
                tag="OCP",
                filename="CV00_OCP",
                phase="cv",
                extra={"ef": p.start, "v": first_rate, "qt": p.qt},
            )
        )

    for kk, (rate, cycles) in enumerate(p.rates_cycles, start=1):
        rate_tag = format_rate_mv(rate)
        steps.append(
            Step(
                n=kk,
                kind="cv",
                direction=direction,
                target=None,
                tag=rate_tag,
                filename=f"CV{kk:02d}_{rate_tag}",
                phase="cv",
                extra={
                    "ei": p.start,
                    "eh": p.upper,
                    "el": p.lower,
                    "ef": p.end,
                    "pn": pn,
                    "v": rate,
                    "cycles": cycles,
                    "cl": 2 * cycles,
                    "si": p.sample_interval,
                    "qt": p.qt,
                    "vertex1": vertex1,
                    "vertex2": vertex2,
                    "from_ocp": (kk == 1 and p.from_ocp),
                },
            )
        )

    return steps
