# -*- coding: utf-8 -*-
"""
原位 EIS 与多扫速 CV 实验流程的数据模型、步骤生成与参数校验（与具体仪器无关）。

电池类型与方向规则：
- CATHODE（正极半电池）：先充后放；化成 充→上限 后 放→下限；步进 先充电(递增) 后放电(递减)；CV 从下限开始向上扫 pn=p
- ANODE（负极半电池）：  先放后充；化成 放→下限 后 充→上限；步进 先放电(递减) 后充电(递增)；CV 从上限开始向下扫 pn=n
- FULL（全电池）：      与正极半电池相同（电位为全电池电压，无参比电极）
"""
from dataclasses import dataclass, field
from decimal import Decimal
from enum import Enum
import math
from typing import Optional

CHI_DEFAULT_CP_TIME_LIMIT = 100000.0
DONGHUA_DEFAULT_CP_TIME_LIMIT = 720000.0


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
    定点紧凑数值格式化：不使用科学计数法，最多保留 10 位小数，去除多余尾随零。
    示例：0.000045 -> "0.000045"，4.5 -> "4.5"，100000.0 -> "100000"，1e-7 -> "0.0000001"。
    """
    xf = float(x)
    if not math.isfinite(xf):
        raise ValueError(f"数值必须为有限实数，不能为 {x!r}。")
    if xf == 0.0:
        return "0"
    s = f"{xf:.10f}"
    if "." in s:
        s = s.rstrip("0").rstrip(".")
    return "0" if s in ("-0", "") else s


def format_rate_mv(v_v_per_s: float) -> str:
    """将扫速（V/s）转为 mV/s 标签，小数点用 p 表示（0.0001 -> '0p1'，0.001 -> '1'）。"""
    return fmt_num(v_v_per_s * 1000.0).replace(".", "p")


def _voltage_mv_tag(v: float) -> str:
    """将电压（V）转为 mV 标签，负电位前加 N（如 -0.5 V -> 'N500'，2.5 V -> '2500'）。"""
    mv = int(round(float(v) * 1000.0))
    return f"N{abs(mv)}" if mv < 0 else str(mv)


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
    cp_time_limit: float = CHI_DEFAULT_CP_TIME_LIMIT  # 单步恒流最大时间（s）
    cp_interval: float = 10                      # 恒流采样间隔（s）
    capacity_mah: Optional[float] = None         # 可选：电池容量（mAh），用于预估恒流时间与 CHI 自动拆分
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


def cp_split_count(p: InsituParams) -> int:
    """计算单个恒流步在给定容量和 cp_time_limit 下需拆分的连续块数（>= 1）。"""
    if (
        p.capacity_mah is not None
        and math.isfinite(p.capacity_mah)
        and p.capacity_mah > 0
        and math.isfinite(p.current)
        and p.current > 0
        and math.isfinite(p.cp_time_limit)
        and p.cp_time_limit > 0
    ):
        est = estimate_max_cp_time(p.capacity_mah, p.current)
        return max(1, math.ceil(est / p.cp_time_limit))
    return 1


def initial_eis_count(p: InsituParams) -> int:
    """返回第一段阶梯 EIS 之前的初始 EIS 总条数（开路 EIS + 化成 EIS），供导入时填写“初始段数”。"""
    n = max(0, int(p.n_ocp_eis))
    if p.do_formation:
        if p.formation_eis == "ocp":
            n += 1
        elif p.formation_eis == "cutoff":
            n += 2
    return n


def insitu_warnings(p: InsituParams) -> list[str]:
    """返回原位 EIS 参数的非阻断提示（容量超时、两段阶梯衔接、不化成时首点方向等）。"""
    warns: list[str] = []
    if (
        p.capacity_mah is not None
        and math.isfinite(p.capacity_mah)
        and p.capacity_mah > 0
        and math.isfinite(p.current)
        and p.current > 0
        and math.isfinite(p.cp_time_limit)
        and p.cp_time_limit > 0
    ):
        est = estimate_max_cp_time(p.capacity_mah, p.current)
        if est > p.cp_time_limit:
            warns.append(
                f"按容量 {fmt_num(p.capacity_mah)} mAh、电流 {fmt_num(p.current)} A 估算，"
                f"单段完整充放电约需 {est:.0f} s，超过恒流时间上限 {fmt_num(p.cp_time_limit)} s，"
                f"辰华宏会把每个恒流步自动拆成 {math.ceil(est / p.cp_time_limit)} 段；"
                f"东华请把恒流时间上限调大到 {math.ceil(est)} s 以上。"
            )

    eps = 1e-9
    # G2: 两段阶梯列表衔接检查
    if p.charge_points and p.discharge_points:
        if all(math.isfinite(v) for v in p.charge_points) and all(math.isfinite(v) for v in p.discharge_points):
            if p.cell_type == CellType.ANODE:
                # 先放后充：充电首点低于放电末点时，充电恒流会立即满足并将电池强拉至目标电位
                if p.charge_points[0] < p.discharge_points[-1] - eps:
                    warns.append(
                        f"第二段（充电）首点 {fmt_num(p.charge_points[0])} V 低于第一段（放电）末点 "
                        f"{fmt_num(p.discharge_points[-1])} V，恒流步可能立即满足并跳过该段充放电。"
                    )
            else:
                # 先充后放：放电首点高于充电末点时同理
                if p.discharge_points[0] > p.charge_points[-1] + eps:
                    warns.append(
                        f"第二段（放电）首点 {fmt_num(p.discharge_points[0])} V 高于第一段（充电）末点 "
                        f"{fmt_num(p.charge_points[-1])} V，恒流步可能立即满足并导致后续 EIS 强行极化。"
                    )

    # G2: 关闭化成时，提醒首点需位于开路电位的前进方向上
    if not p.do_formation:
        dis_first = p.cell_type == CellType.ANODE
        if not (p.discharge_points if dis_first else p.charge_points):
            dis_first = not dis_first            # 先测的方向没有取点：分两次测的第二次
        if dis_first:
            warns.append("已关闭化成循环：请确保首个放电阶梯点低于电池当前开路电位（OCP），否则第一步恒流会立即结束。")
        else:
            warns.append("已关闭化成循环：请确保首个充电阶梯点高于电池当前开路电位（OCP），否则第一步恒流会立即结束。")

    return warns


def _is_finite_num(v) -> bool:
    try:
        return math.isfinite(float(v))
    except (TypeError, ValueError):
        return False


def validate_insitu(p: InsituParams, warnings: Optional[list[str]] = None) -> list[str]:
    """校验原位 EIS 通用参数，返回中文错误信息列表（空列表表示通过）。"""
    errors: list[str] = []

    scalar_checks = [
        ("上限电位", p.upper),
        ("下限电位", p.lower),
        ("恒流电流", p.current),
        ("高频", p.f_high),
        ("低频", p.f_low),
        ("交流振幅", p.amp),
        ("静置/延迟时间", p.qt),
        ("恒流时间上限", p.cp_time_limit),
        ("恒流采样间隔", p.cp_interval),
    ]
    if p.capacity_mah is not None:
        scalar_checks.append(("电池容量", p.capacity_mah))

    non_finite_found = False
    for name, val in scalar_checks:
        if not _is_finite_num(val):
            errors.append(f"{name} 必须为有限数值（不能为 NaN 或 Inf）。")
            non_finite_found = True

    for label, pts in (("充电取点", p.charge_points), ("放电取点", p.discharge_points)):
        bad_pts = [v for v in pts if not _is_finite_num(v)]
        if bad_pts:
            errors.append(f"{label}包含非有限数值（NaN/Inf）：{bad_pts}。")
            non_finite_found = True

    if non_finite_found:
        return errors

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

    non_finite_found = False
    for name, val in (
        ("上限电位", p.upper),
        ("下限电位", p.lower),
        ("起始电位", p.start),
        ("终止电位", p.end),
        ("静置时间", p.qt),
        ("电位采样间隔", p.sample_interval),
    ):
        if not _is_finite_num(val):
            errors.append(f"{name} 必须为有限数值（不能为 NaN 或 Inf）。")
            non_finite_found = True

    for idx, (rate, _) in enumerate(p.rates_cycles, start=1):
        if not _is_finite_num(rate):
            errors.append(f"第 {idx} 组扫速必须为有限数值（不能为 NaN 或 Inf）。")
            non_finite_found = True

    if non_finite_found:
        return errors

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
            tag = f"F{d}{_voltage_mv_tag(target_v)}"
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
            tag = f"{d}{_voltage_mv_tag(v)}"
            _add_cp(d, v, tag, phase_name)
            _add_eis(d, v, tag, phase_name)

    return steps


def build_cv_steps(p: CVParams) -> list[Step]:
    """
    构建多扫速 CV 实验步骤序列：
    - 若 from_ocp 为 True：先加一条预扫描 LSV（CV00_OCP，OCP → start）；
    - 随后按 rates_cycles 生成各扫速 CV（CV01_0p1, CV02_0p2, ...）。

    东华 Multiple CV 顶点规则（M2）：
    - from_ocp=True 或 start 等于默认起始界限时：vertex1 = 起始界限，vertex2 = 另一界限；
    - from_ocp=False 且 start 严格位于 (lower, upper) 内部时：
      vertex1 = 首扫方向远端界限（正极/全电池 → upper；负极 → lower），vertex2 = 另一界限，
      保证首扫方向与电池类型及 CHI 完全一致。
    """
    steps: list[Step] = []
    if p.cell_type == CellType.ANODE:
        pn = "n"
        direction = "D"
        default_start, far_limit = p.upper, p.lower
    else:
        pn = "p"
        direction = "C"
        default_start, far_limit = p.lower, p.upper

    eps = 1e-9
    if not p.from_ocp and (p.lower + eps < p.start < p.upper - eps):
        vertex1, vertex2 = far_limit, default_start
    else:
        vertex1, vertex2 = default_start, far_limit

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
