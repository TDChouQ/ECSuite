# -*- coding: utf-8 -*-
"""
新威（Neware）BTS 原始数据 .ndax / .nda 的读取。

数据点由 NewareNDA（BSD-3-Clause，© SES AI，https://github.com/d-cogswell/NewareNDA）解析；
这里只做两件事：转换成 CellData，以及从 .ndax 里的 Step.xml 读标称比容量、活性物质质量和各工步的设定倍率。

Step.xml（工步程序）里用到的字段：
  Head_Info/SpecificCap   标称比容量（mAh/g）
  Head_Info/SCQ           活性物质质量（µg，取整）
  Head_Info/SCQ_F         活性物质质量（mg）× 1e-5，即质量(g) = SCQ_F × 100
                          （BTS 8.0 的 8 个真实文件核对过：SCQ、SCQ_F 和设定电流三者一致）
  StepN（Step_ID=N）/Limit/Main/Rate、Curr   设定倍率（C）、设定电流（mA，按 3 位小数取整）
工步编辑器另存过的程序（RateType 103）没有 SpecificCap 和 Rate，只剩 Curr、SCQ、SCQ_F。
"""
from __future__ import annotations

import logging
import re
import zipfile
import xml.etree.ElementTree as ET
from pathlib import Path

import numpy as np
import pandas as pd

from .model import CellData, StepInfo, display_name

STATUS_NAMES = {
    "CC_Chg": "恒流充电", "CC_DChg": "恒流放电", "CV_Chg": "恒压充电", "CV_DChg": "恒压放电",
    "CCCV_Chg": "恒流恒压充电", "CCCV_DChg": "恒流恒压放电", "CP_Chg": "恒功率充电", "CP_DChg": "恒功率放电",
    "CR_DChg": "恒阻放电", "CPCV_Chg": "恒功率恒压充电", "CPCV_DChg": "恒功率恒压放电",
    "Rest": "静置", "Pause": "暂停", "Pulse": "脉冲", "SIM": "工况模拟", "OCV": "开路电压", "Control": "控制",
}
MASS_CHECK_TOL = 0.02
CURR_DECIMALS_TOL = 0.0005          # BTS 按 3 位小数写 Curr（mA）
SCQ_TOL_UG = 1.0                    # SCQ 是取整的微克数
PAUSE_WARN_S = 600.0                # 同一个工步里电脑时钟比工步时间多走这么久，算一次停顿


def _kind(status: str) -> str:
    if status.endswith("_DChg"):
        return "discharge"
    if status.endswith("_Chg"):
        return "charge"
    if status == "Rest":
        return "rest"
    return "other"


def _float(el, path):
    node = el.find(path) if el is not None else None
    if node is None:
        return None
    try:
        v = float(node.get("Value"))
    except (TypeError, ValueError):
        return None
    return v if np.isfinite(v) else None


def _program_info(path: Path) -> dict:
    """读 .ndax 里的 Step.xml。读不到时返回空 dict。"""
    try:
        with zipfile.ZipFile(path) as zf:
            raw = zf.read("Step.xml")
        # 文件声明为 GB2312，expat 不支持多字节编码：先解码，再去掉声明
        text = raw.decode("gb18030", errors="replace")
        text = re.sub(r"^\s*<\?xml[^>]*\?>", "", text)
        root = ET.fromstring(text)
    except (KeyError, zipfile.BadZipFile, ET.ParseError, OSError, LookupError, ValueError):
        return {}
    cfg = root.find("config")
    if cfg is None:
        return {}
    head = cfg.find("Head_Info")
    info = {"specific_cap": _float(head, "SpecificCap"), "scq_f": _float(head, "SCQ_F"),
            "scq": _float(head, "SCQ"), "steps": {}}
    sinfo = cfg.find("Step_Info")
    if sinfo is not None:
        for st in sinfo:
            try:
                sid = int(st.get("Step_ID"))
            except (TypeError, ValueError):
                continue
            main = st.find("Limit/Main")
            info["steps"][sid] = {"rate": _float(main, "Rate"), "curr": _float(main, "Curr")}
    return info


def _restarts(df, status: np.ndarray) -> np.ndarray:
    """每个数据点是不是“同一个工步号又从头执行了一遍”的第一个点。

    NewareNDA 的一部分读法里 Step 是按工步号（Step_Index）的变化数出来的，同一个工步连续执行几遍
    （循环体里只有这一个带数据的工步）会被并成一个工步，只剩最后一遍的末容量。重新执行的标志：
    工步时间变小；充放电工步还要求工步内累计容量同时变小（只有时间倒退、容量接着涨的，是时钟问题，不拆）。"""
    t = df["Time"].to_numpy(float)
    back = np.r_[False, t[1:] < t[:-1]]
    if not back.any():
        return back
    uniq, inv = np.unique(status, return_inverse=True)
    kind = np.array([_kind(u) for u in uniq])[inv]
    cap = np.where(kind == "charge", np.abs(df["Charge_Capacity(mAh)"].to_numpy(float)),
                   np.where(kind == "discharge", np.abs(df["Discharge_Capacity(mAh)"].to_numpy(float)), 0.0))
    cap_back = np.r_[False, cap[1:] < cap[:-1]]
    is_cd = (kind == "charge") | (kind == "discharge")
    return back & (cap_back | ~is_cd)


def _hours(seconds: float) -> str:
    return f"{seconds / 86400:.2f} 天" if seconds >= 86400 else f"{seconds / 3600:.1f} 小时"


def _pause_note(inc: np.ndarray, step_time: np.ndarray, step_of: np.ndarray) -> str:
    """测试中途停过（暂停、断电、关软件）时的读取提示；没有停顿时返回空串。

    只看同一个工步内部：相邻两点的电脑时钟比工步时间多走了多少。跨工步的不看——
    上一个工步最后一个记录点到工步结束之间本来就可能隔很久。"""
    same = np.r_[False, step_of[1:] == step_of[:-1]]
    extra = np.where(same, inc - np.diff(step_time, prepend=step_time[0]), 0.0)
    gaps = extra[extra > PAUSE_WARN_S]
    if not len(gaps):
        return ""
    return (f"测试中途停过 {len(gaps)} 次（共 {_hours(float(gaps.sum()))}，最长一次 {_hours(float(gaps.max()))}）。"
            "电压–时间图和 GITT 表里的“开始时间”按电脑时钟算，包含停顿的时间；容量和 GITT 的 τ 不受影响。")


def _cycle_number_note(cell: CellData, neware_cycle: np.ndarray) -> str:
    """本程序的圈号和新威文件里记的循环号从哪一圈开始不一样；完全一样时返回空串。

    本程序按充放电方向重新分圈（和蓝电一致），新威的循环号由工步程序里的循环工步决定，
    有多个循环段的程序（如倍率测试）里两者会差几圈。每一圈取它第一个充放电工步的第一个点来对照。"""
    theirs: dict[int, int] = {}
    for s in cell.steps:
        if s.kind in ("charge", "discharge") and s.first_row >= 0 and s.cycle >= 0 and s.cycle not in theirs:
            try:
                theirs[s.cycle] = int(neware_cycle[s.first_row])
            except (TypeError, ValueError):
                return ""
    off = [c for c in sorted(theirs) if theirs[c] != c + 1]
    if not off:
        return ""
    first, last = off[0], max(theirs)
    text = f"第 {first + 1} 圈起和新威软件的循环号不同（这里的第 {first + 1} 圈是新威的第 {theirs[first]} 圈"
    if last != first:
        text += f"，第 {last + 1} 圈是新威的第 {theirs[last]} 圈"
    return text + "）；各圈的容量不受影响"


def read_neware(path) -> CellData:
    """读取新威 .ndax / .nda 文件（只读）。"""
    path = Path(path)
    try:
        import NewareNDA
    except ImportError as e:                                   # pragma: no cover - 打包遗漏时
        raise RuntimeError("缺少 NewareNDA 组件，无法读取新威文件。") from e
    logging.getLogger("newarenda").setLevel(logging.ERROR)
    try:
        df = NewareNDA.read(str(path), software_cycle_number=False, log_level="ERROR")
    except Exception as e:
        raise ValueError(f"无法读取新威文件：{e}") from e
    if df is None or len(df) == 0:
        raise ValueError("新威文件里没有数据点。")
    warnings: list[str] = []

    status = df["Status"].astype(str).to_numpy()
    step_no = df["Step"].to_numpy()
    prog_id = df["Step_Index"].to_numpy()
    # 工步：按 Step（执行顺序）分组
    new_step = np.r_[True, step_no[1:] != step_no[:-1]]
    restart = _restarts(df, status) & ~new_step
    if restart.any():
        new_step |= restart
    change = np.flatnonzero(new_step)
    bounds = np.r_[change, len(df)]
    steps, step_of = [], np.empty(len(df), dtype=np.int64)
    for k in range(len(change)):
        a, b = int(bounds[k]), int(bounds[k + 1]) - 1
        st = status[a]
        steps.append(StepInfo(index=k, kind=_kind(st), mode_name=STATUS_NAMES.get(st, st),
                              first_row=a, last_row=b))
        step_of[a:b + 1] = k

    kinds = np.array([s.kind for s in steps])[step_of]
    chg_cap = df["Charge_Capacity(mAh)"].to_numpy(float)
    dch_cap = df["Discharge_Capacity(mAh)"].to_numpy(float)
    chg_e = df["Charge_Energy(mWh)"].to_numpy(float)
    dch_e = df["Discharge_Energy(mWh)"].to_numpy(float)
    cap = np.where(kinds == "charge", chg_cap, np.where(kinds == "discharge", dch_cap, 0.0))
    eng = np.where(kinds == "charge", chg_e, np.where(kinds == "discharge", dch_e, 0.0))

    ts = pd.to_datetime(df["Timestamp"])
    secs = (ts - ts.iloc[0]).dt.total_seconds().to_numpy(float)
    inc = np.diff(secs, prepend=secs[0])
    if np.any(inc < 0):
        warnings.append("测试时钟有回退（可能断电恢复），回退处的时间增量按 0 处理。")
    time_s = np.cumsum(np.clip(inc, 0, None))
    pause = _pause_note(inc, df["Time"].to_numpy(float), step_of)
    if pause:
        warnings.append(pause)

    cell = CellData(
        name=display_name(path), path=str(path), source="neware",
        time_s=time_s, step_time_s=df["Time"].to_numpy(float),
        voltage_V=df["Voltage"].to_numpy(float), current_mA=df["Current(mA)"].to_numpy(float),
        capacity_mAh=np.abs(cap), energy_mWh=np.abs(eng), step=step_of, steps=steps,
        info={"仪器": "新威", "开始时间": str(ts.iloc[0])}, warnings=warnings)
    if "Cycle" in df.columns:
        diff = _cycle_number_note(cell, df["Cycle"].to_numpy())
        if diff:
            cell.info["圈号"] = diff

    # 工步程序：标称比容量、设定倍率、质量
    prog = _program_info(path) if path.suffix.lower() == ".ndax" else {}
    if prog:
        cell.nominal_mAh_g = prog.get("specific_cap") if (prog.get("specific_cap") or 0) > 0 else None
        for s in steps:
            p = prog["steps"].get(int(prog_id[s.first_row]))
            if p and s.kind in ("charge", "discharge"):
                s.set_rate_C = p["rate"] if (p["rate"] or 0) > 0 else None
                s.set_current_mA = p["curr"] if (p["curr"] or 0) > 0 else None
        _resolve_mass(cell, prog)
    if cell.mass_g is None:
        warnings.append("文件里没有可用的活性物质质量，请手动填写，否则只能算容量（mAh），不能算比容量。")
    return cell


def _resolve_mass(cell: CellData, prog: dict) -> None:
    """质量以 SCQ_F 为准。

    有 SCQ（µg）时两者要一致才采用；没有 SCQ 时（较老的文件）退回到和设定电流核对。
    采用后如果设定电流和“倍率 × 比容量 × 质量”对不上，只提示不拒绝：BTS 里改过质量后，
    设定电流可能还是按旧质量算的，实际施加的是设定电流。
    """
    scq_f, scq = prog.get("scq_f"), prog.get("scq")
    if not scq_f or scq_f <= 0:
        return
    mass = scq_f * 100.0
    spec = cell.nominal_mAh_g
    checks = []
    if spec:
        for s in cell.steps:
            if s.set_rate_C and s.set_current_mA:
                expect = s.set_rate_C * spec * mass
                checks.append(abs(expect - s.set_current_mA) <= max(MASS_CHECK_TOL * s.set_current_mA,
                                                                    CURR_DECIMALS_TOL + 1e-9))
    if scq and scq > 0:
        if abs(scq - mass * 1e6) > SCQ_TOL_UG:
            cell.warnings.append(f"工步程序里两处活性物质质量不一致（{scq / 1000:.4g} mg 和 "
                                 f"{mass * 1000:.4g} mg），未采用，请手动填写质量。")
            return
    elif not (checks and any(checks)):
        if checks:
            cell.warnings.append(f"工步程序里的质量（{mass * 1000:.4g} mg）和设定电流对不上，未采用，请手动填写质量。")
        return
    cell.mass_g, cell.mass_source = mass, "file"
    if checks and not any(checks):
        cell.warnings.append(f"工步程序里的设定电流和“倍率 × 比容量 × 质量（{mass * 1000:.4g} mg）”对不上，"
                             "可能在 BTS 里改过质量；比容量按文件里的质量计算，请核对。")
