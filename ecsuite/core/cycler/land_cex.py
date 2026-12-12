# -*- coding: utf-8 -*-
"""
蓝电（LAND / LANHE）原始数据文件 .cex 的读取，纯 Python，不依赖蓝电软件或 DLL。

格式说明
--------
蓝电没有公开 .cex 格式。下面的结构是用蓝电 LANDdt V7.4.7.6 的数据接口 LANDCex_x64.dll
作为对照，在真实测试文件上逐点比对得出的；对照测试见 tests/test_land_cex.py。
只支持 LANDdt V7 写出的文件（文件头偏移 6 处的格式号为 4）；更早的格式会明确报错。

文件头（64 字节，小端）
  0x00  4B  魔数 10 11 09 88
  0x06  u8  格式号（V7 为 4）
  0x18  u16 电压量程（V）
  0x1A  u16 电流量程（mA）
  0x1C  f32 活性物质质量（g），未填写时为 0
  0x30  u32 测试开始时间（Unix 秒，测试电脑的本地时钟）
  0x38  f32 标称比容量（mAh/g），用于按 C 倍率设定电流

之后是 16 字节对齐的单元流，三种单元：
  数据块   aa aa ff ff <标识 4B> ... bb bb ff ff <同样 4B>（工步程序等，读取时整体跳过）
  控制记录 xx cc ff ff ...（第一个字节为 cc 或 cd）
           cd 22：一个新工步开始。+6 u16 程序里的工步号（最高位为 1），+8 u8 工步类型，
                  +12 u32 Unix 开始时间
           cc 23：紧跟在 cd 22 后面时是该工步的设定值。+10 i16 设定电流（计数，换算同电流），
                  +12 f32 设定倍率（C）
           其余（cc 33 / 44 / 88 等：整点时间戳、循环标记、断电恢复）不影响数据点，读取时忽略
  数据点   +0 u32 测试时钟（0.01 s）；+4 i16 电压计数；+6 i16 电流计数；
           +8 f32 工步容量（Ah）；+12 f32 工步能量（Wh）

换算（和蓝电 DLL 的浮点运算逐位一致）
  电压 V  = float32(计数 × 2 × 电压量程 / 32256)                     （双精度算后取单精度）
  电流 mA = float32( float32(float32(计数) × 2 × 电流量程[A]) / 32256 ) × 1000（单精度）
  容量 mAh、能量 mWh = float32(存储值) × 1000（单精度）

时间
  测试时钟可能因为断电恢复而回退。比上一个保留点早 0.01–12.00 s 的点是恢复时重写的
  重复点，丢弃（蓝电软件也不显示）；早得更多的点保留，但时间增量记为 0。
  新工步的第一个数据点不计入它和上一点之间的间隔。
  测试时间、工步时间按 0.01 s 的整数累加后再换成秒，和 DLL 的差别在 1e-9 s 以内。

循环号（和蓝电软件一致）
  以第一个充电或放电工步的方向为准：先放电的测试，每次“充电之后又开始放电”算新一圈；
  先充电的测试反之。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

MAGIC = b"\x10\x11\x09\x88"
HEADER_SIZE = 0x40
SUPPORTED_FORMAT = 4
FULL_SCALE = 32256
BACKSTEP_DROP_TICKS = 1200          # 时钟回退不超过 12.00 s 的点丢弃
TICKS_PER_SECOND = 100

# 工步类型代码 → 名称（取自蓝电 DLL 的 GetDescriptionOfMode）
MODE_NAMES = {
    2: "恒流放电", 3: "恒流充电", 4: "恒压放电", 5: "恒压充电",
    19: "恒功率放电", 20: "恒功率充电", 21: "恒阻充电", 22: "恒阻放电",
    26: "直流内阻检测", 112: "静置", 114: "CCCV放电", 115: "CCCV充电",
    116: "悬挂", 117: "倍率放电", 118: "倍率充电", 121: "随机静置", 127: "温箱联动",
}
DISCHARGE_MODES = frozenset({2, 4, 19, 22, 114, 117})
CHARGE_MODES = frozenset({3, 5, 20, 21, 115, 118})
REST_MODES = frozenset({112, 121})

_REC = np.dtype([("t", "<u4"), ("v", "<i2"), ("i", "<i2"), ("q", "<f4"), ("e", "<f4")])


class CexFormatError(ValueError):
    """文件不是可识别的蓝电 .cex 文件。消息面向用户（中文）。"""


@dataclass
class CexStep:
    index: int            # 实际执行的第几个工步（从 0 开始）
    mode: int             # 工步类型代码
    mode_name: str
    program_step: int     # 工步程序里的工步号（从 1 开始）
    cycle: int            # 循环号（从 0 开始，和蓝电软件一致）
    start_unix: int       # 工步开始时间（Unix 秒）
    first_row: int        # 本工步第一个数据点的行号；没有数据点时为 -1
    last_row: int         # 本工步最后一个数据点的行号；没有数据点时为 -1
    set_rate_C: float | None = None        # 程序设定倍率（C）
    set_current_mA: float | None = None    # 程序设定电流（mA，绝对值）

    @property
    def kind(self) -> str:
        """'charge' | 'discharge' | 'rest' | 'other'"""
        if self.mode in CHARGE_MODES:
            return "charge"
        if self.mode in DISCHARGE_MODES:
            return "discharge"
        if self.mode in REST_MODES:
            return "rest"
        return "other"


@dataclass
class CexData:
    """一个 .cex 文件的全部数据点。数组长度相同，一行一个数据点。"""
    test_time_s: np.ndarray       # 测试时间（s）
    step_time_s: np.ndarray       # 工步时间（s）
    voltage_V: np.ndarray
    current_mA: np.ndarray        # 充电为正、放电为负
    capacity_mAh: np.ndarray      # 工步容量（每个工步从 0 开始，非负）
    energy_mWh: np.ndarray        # 工步能量（每个工步从 0 开始，非负）
    step: np.ndarray              # 所属工步（CexStep.index）
    cycle: np.ndarray             # 所属循环（从 0 开始）
    steps: list[CexStep]
    mass_g: float                 # 活性物质质量（g），0 表示未填写
    voltage_range_V: int
    current_range_mA: int
    start_unix: int
    nominal_mAh_g: float | None = None     # 标称比容量（mAh/g）
    warnings: list[str] = field(default_factory=list)

    def __len__(self) -> int:
        return len(self.test_time_s)


def _find_blocks(buf: bytes, units: np.ndarray, start: int) -> tuple[np.ndarray, int | None]:
    """标出数据块占用的单元；返回 (掩码, 截断位置)。截断位置是最后一个没有结尾的数据块的起点。"""
    n = len(units)
    mask = np.zeros(n, dtype=bool)
    cand = np.flatnonzero((units[:, 0] == 0xAA) & (units[:, 1] == 0xAA)
                          & (units[:, 2] == 0xFF) & (units[:, 3] == 0xFF))
    k_end = -1
    for k in cand:
        if k <= k_end:
            continue                      # 在上一个数据块内部
        off = start + 16 * int(k)
        tail = b"\xbb\xbb\xff\xff" + buf[off + 4:off + 8]
        e = off + 16
        while True:
            e = buf.find(tail, e)
            if e < 0 or (e - start) % 16 == 0:
                break
            e += 1
        if e < 0:
            return mask, int(k)
        k_end = (e - start) // 16
        mask[k:k_end + 1] = True
    return mask, None


def _assign_cycles(modes: list[int]) -> list[int]:
    first = next((m for m in modes if m in CHARGE_MODES or m in DISCHARGE_MODES), None)
    lead, other = ((DISCHARGE_MODES, CHARGE_MODES) if first in DISCHARGE_MODES
                   else (CHARGE_MODES, DISCHARGE_MODES))
    cycle, seen_other, out = 0, False, []
    for m in modes:
        if m in lead and seen_other:
            cycle += 1
            seen_other = False
        if m in other:
            seen_other = True
        out.append(cycle)
    return out


def parse_cex_bytes(buf: bytes) -> CexData:
    """解析 .cex 文件的全部字节。"""
    if len(buf) < HEADER_SIZE or buf[:4] != MAGIC:
        raise CexFormatError("不是蓝电 .cex 文件（文件头不对）。")
    fmt = buf[6]
    if fmt != SUPPORTED_FORMAT:
        raise CexFormatError(
            f"这个 .cex 文件是较早版本的蓝电软件保存的（格式号 {fmt}），暂不支持直接读取。"
            "请用新版蓝电数据软件（LANDdt V7）打开后另存，再导入。")
    v_range = int.from_bytes(buf[0x18:0x1A], "little")
    i_range = int.from_bytes(buf[0x1A:0x1C], "little")
    if v_range == 0 or i_range == 0:
        raise CexFormatError("文件头里的量程为 0，文件可能已损坏。")
    mass = float(np.frombuffer(buf, "<f4", 1, 0x1C)[0])
    nominal = float(np.frombuffer(buf, "<f4", 1, 0x38)[0])
    nominal = nominal if np.isfinite(nominal) and 1.0 <= nominal <= 1e5 else None
    start_unix = int.from_bytes(buf[0x30:0x34], "little")
    warnings: list[str] = []

    nunits = (len(buf) - HEADER_SIZE) // 16
    if (len(buf) - HEADER_SIZE) % 16:
        warnings.append("文件末尾有不完整的记录，已忽略（测试可能仍在进行）。")
    units = np.frombuffer(buf, np.uint8, nunits * 16, HEADER_SIZE).reshape(nunits, 16)
    in_block, cut = _find_blocks(buf, units, HEADER_SIZE)
    if cut is not None:
        warnings.append("文件末尾的数据块没有结束标记，之后的内容已忽略（测试可能仍在进行）。")
        in_block[cut:] = True
    is_ctrl = ~in_block & (units[:, 1] == 0xCC) & (units[:, 2] == 0xFF) & (units[:, 3] == 0xFF)
    is_data = ~in_block & ~is_ctrl
    data_pos = np.flatnonzero(is_data)
    raw = units[is_data].copy().view(_REC).reshape(-1)

    # 工步开始标记（cd 22），记下它之前有多少个数据单元
    step_marks = []
    for k in np.flatnonzero(is_ctrl & (units[:, 0] == 0xCD) & (units[:, 4] == 0x22)):
        u = units[k].tobytes()
        step_marks.append((int(np.searchsorted(data_pos, k)),
                           int(u[8]), int.from_bytes(u[6:8], "little") & 0x7FFF,
                           int.from_bytes(u[12:16], "little")))
    if not step_marks:
        raise CexFormatError("文件里没有工步记录（测试可能还没开始）。")

    # 紧跟 cd 22 的 cc 23：工步设定值
    set_vals: dict[int, tuple[float, float]] = {}
    ctrl_idx = np.flatnonzero(is_ctrl)
    s_no = -1
    prev_was_mark = False
    for k in ctrl_idx:
        u = units[k]
        if u[0] == 0xCD and u[4] == 0x22:
            s_no += 1
            prev_was_mark = True
            continue
        if prev_was_mark and u[0] == 0xCC and u[4] == 0x23:
            ub = u.tobytes()
            rate = float(np.frombuffer(ub, "<f4", 1, 12)[0])
            cnt = int.from_bytes(ub[10:12], "little", signed=True)
            cur = abs(float(np.float32(np.float32(cnt) * np.float32(2 * i_range / 1000)
                                       / np.float32(FULL_SCALE)) * np.float32(1000)))
            set_vals[s_no] = (rate if np.isfinite(rate) and rate > 0 else None, cur if cur > 0 else None)
        prev_was_mark = False

    # 逐点：丢弃回退的重复点，累加时间，划分工步
    t_raw = raw["t"].astype(np.int64)
    n_raw = len(t_raw)
    keep = np.zeros(n_raw, dtype=bool)
    test_ticks = np.zeros(n_raw, dtype=np.int64)
    step_ticks = np.zeros(n_raw, dtype=np.int64)
    step_of = np.full(n_raw, -1, dtype=np.int64)
    mark_at = {}
    for s, (pos, *_rest) in enumerate(step_marks):
        mark_at[pos] = s                  # 同一位置有多个标记时取最后一个
    cur_step, pending_new, prev_t = -1, False, None
    tt = st = 0
    first_after_mark = False
    for j in range(n_raw):
        if j in mark_at:
            cur_step, pending_new, first_after_mark = mark_at[j], True, True
        t = int(t_raw[j])
        if prev_t is not None and 0 < prev_t - t <= BACKSTEP_DROP_TICKS:
            first_after_mark = False
            continue
        if cur_step < 0:
            continue                      # 第一个工步之前的点
        d = 0 if (prev_t is None or first_after_mark) else max(0, t - prev_t)
        tt += d
        if pending_new:
            st, pending_new = 0, False
        else:
            st += d
        keep[j] = True
        test_ticks[j], step_ticks[j], step_of[j] = tt, st, cur_step
        prev_t, first_after_mark = t, False
    before_first = int(np.count_nonzero(np.arange(n_raw) < step_marks[0][0]))
    if before_first:
        warnings.append(f"有 {before_first} 个数据点出现在第一个工步之前，已忽略。")

    rec = raw[keep]
    step_of = step_of[keep]
    modes = [m for _, m, _, _ in step_marks]
    cycles = _assign_cycles(modes)
    unknown = sorted({m for m in modes if m not in MODE_NAMES})
    if unknown:
        warnings.append("包含未知的工步类型代码 " + "、".join(map(str, unknown)) + "，结果请与蓝电软件核对。")

    rows = np.arange(len(rec))
    steps = []
    for s, (_, mode, prog, unix) in enumerate(step_marks):
        idx = rows[step_of == s]
        steps.append(CexStep(index=s, mode=mode, mode_name=MODE_NAMES.get(mode, f"未知模式({mode})"),
                             program_step=prog, cycle=cycles[s], start_unix=unix,
                             first_row=int(idx[0]) if len(idx) else -1,
                             last_row=int(idx[-1]) if len(idx) else -1,
                             set_rate_C=set_vals.get(s, (None, None))[0],
                             set_current_mA=set_vals.get(s, (None, None))[1]))

    f32 = np.float32
    volt = (rec["v"].astype(np.float64) * (2 * v_range) / FULL_SCALE).astype(f32)
    i_scale_A = f32(2 * i_range / 1000)
    curr = (rec["i"].astype(f32) * i_scale_A / f32(FULL_SCALE)).astype(f32) * f32(1000)
    cap = rec["q"].astype(f32) * f32(1000)
    eng = rec["e"].astype(f32) * f32(1000)
    return CexData(
        test_time_s=test_ticks[keep] / TICKS_PER_SECOND,
        step_time_s=step_ticks[keep] / TICKS_PER_SECOND,
        voltage_V=volt.astype(np.float64),
        current_mA=curr.astype(np.float64),
        capacity_mAh=cap.astype(np.float64),
        energy_mWh=eng.astype(np.float64),
        step=step_of,
        cycle=np.asarray(cycles, dtype=np.int64)[step_of] if len(step_of) else np.zeros(0, np.int64),
        steps=steps, mass_g=mass, voltage_range_V=v_range, current_range_mA=i_range,
        start_unix=start_unix, nominal_mAh_g=nominal, warnings=warnings)


def read_cex(path) -> CexData:
    """读取蓝电 .cex 文件（只读，不修改原文件）。"""
    data = Path(path).read_bytes()
    return parse_cex_bytes(data)
