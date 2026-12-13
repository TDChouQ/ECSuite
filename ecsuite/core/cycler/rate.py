# -*- coding: utf-8 -*-
"""倍率识别：每个充放电工步的倍率 → 每圈标签 → 连续同标签的圈合成“段”。"""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import pandas as pd

from .model import CellData

COMMON_RATES = (0.02, 0.05, 0.1, 0.2, 0.25, 0.33, 0.5, 1, 2, 3, 4, 5, 10, 20)
SNAP_TOL = 0.05
CLUSTER_TOL = 0.03          # 按实测电流定倍率时，相差不到 3% 的工步算同一个倍率
CC_BAND = 0.02              # 恒流段：电流在工步最大电流 2% 以内的点
FORMATION_MAX_CYCLES = 5    # 开头不超过这么多圈、之后一直是同一个倍率而且圈数更多：算化成


@dataclass
class StepRate:
    value: float          # 数值
    unit: str             # 'C' | 'mA/g' | 'mA'
    source: str           # 'program' | 'current'


def _sig(x: float, n: int = 2) -> float:
    if x == 0 or not np.isfinite(x):
        return x
    return float(f"{x:.{n}g}")


def snap_rate(c: float) -> float:
    for r in COMMON_RATES:
        if abs(c - r) <= SNAP_TOL * r:
            return float(r)
    return _sig(c, 2)


def format_rate(r: StepRate | None) -> str:
    if r is None:
        return ""
    if r.unit == "C":
        v = r.value
        if v >= 1 and abs(v - round(v)) < 1e-9:
            return f"{int(round(v))}C"
        if abs(v - 0.33) < 1e-9:
            return "C/3"
        return f"{v:g}C"
    return f"{r.value:g} {r.unit}"


def _cluster(values: np.ndarray, tol: float = CLUSTER_TOL) -> np.ndarray:
    """把相差不到 tol（相对每一类的最小值）的数并成一类，返回每个数所在类的中位数。

    实测电流在相邻圈之间会有千分之几的起伏（仪器电流分辨率），直接取有效数字会把同一个倍率
    写成几种标签；先聚类，同一类用同一个值。"""
    values = np.asarray(values, float)
    out = values.copy()
    order = np.argsort(values, kind="stable")
    i = 0
    while i < len(order):
        base = values[order[i]]
        j = i
        while j + 1 < len(order) and values[order[j + 1]] <= base * (1 + tol):
            j += 1
        idx = order[i:j + 1]
        out[idx] = np.median(values[idx])
        i = j + 1
    return out


def cc_current(i: np.ndarray) -> float | None:
    """一个充放电工步的恒流段电流（mA，绝对值）；没有非零电流时返回 None。

    恒流恒压工步里恒压段的电流是从恒流值往下衰减的，所以恒流值就是工步里最大的那一档：
    取电流在“最大电流”2% 以内的点的中位数。“最大电流”取第 3 大的值，免得被一两个尖峰带偏。
    不能用分位数：恒压段的点数可以比恒流段多得多。"""
    i = np.abs(np.asarray(i, float))
    i = i[np.isfinite(i) & (i > 0)]
    if not len(i):
        return None
    top = np.sort(i)[::-1]
    ref = top[min(2, len(top) - 1)]
    return float(np.median(i[i >= ref * (1 - CC_BAND)]))


def step_rates(cell: CellData, settings=None) -> list[StepRate | None]:
    """每个充放电工步的倍率；静置等工步为 None。"""
    # 给了设置就只用设置里的值（界面上清空质量后不再回退到文件里的值，和汇总表一致）
    src = settings if settings is not None else cell
    mass = src.mass_g if (src.mass_g or 0) > 0 else None
    nominal = src.nominal_mAh_g if (src.nominal_mAh_g or 0) > 0 else None
    out: list[StepRate | None] = [None] * len(cell.steps)
    measured: list[tuple[int, float]] = []          # (工步下标, 恒流段电流 mA)：没有程序倍率的工步
    for k, s in enumerate(cell.steps):
        if s.kind not in ("charge", "discharge") or s.first_row < 0:
            continue
        if s.set_rate_C:
            out[k] = StepRate(snap_rate(s.set_rate_C), "C", "program")
            continue
        cur = cc_current(cell.current_mA[s.first_row:s.last_row + 1])
        if cur is not None:
            measured.append((k, cur))
    if measured:
        cur = _cluster(np.array([c for _, c in measured]))
        for (k, _), c in zip(measured, cur):
            if mass and nominal:
                out[k] = StepRate(snap_rate(c / (mass * nominal)), "C", "current")
            elif mass:
                out[k] = StepRate(_sig(c / mass, 3), "mA/g", "current")
            else:
                out[k] = StepRate(_sig(c, 3), "mA", "current")
    return out


def cycle_rate_labels(cell: CellData, rates: list[StepRate | None]) -> tuple[list[str], list[str], list[str]]:
    """每圈的充电倍率、放电倍率、合并标签（相同时只写一个，不同时“充x/放y”）。"""
    n = cell.n_cycles
    lab_c, lab_d = [""] * n, [""] * n
    for s, r in zip(cell.steps, rates):
        if r is None or s.cycle < 0:
            continue
        if s.kind == "charge" and not lab_c[s.cycle]:
            lab_c[s.cycle] = format_rate(r)
        elif s.kind == "discharge" and not lab_d[s.cycle]:
            lab_d[s.cycle] = format_rate(r)
    lab = []
    for c, d in zip(lab_c, lab_d):
        if c and d and c != d:
            lab.append(f"充{c}/放{d}")
        else:
            lab.append(c or d)
    return lab_c, lab_d, lab


@dataclass
class RateResult:
    segments: pd.DataFrame        # 段表
    is_rate_test: bool
    note: str


def rate_segments(summary: pd.DataFrame, labels: list[str] | None = None) -> RateResult:
    """把连续同标签的完整圈合成段。labels 可覆盖自动标签（按圈，长度同 summary）。"""
    df = summary
    lab = list(labels) if labels is not None else list(df["rate"])
    rows = []
    cur = None
    for i in range(len(df)):
        if not bool(df["complete"].iloc[i]) or not lab[i]:
            continue
        cyc = int(df["cycle"].iloc[i])
        if cur is not None and cur["label"] == lab[i] and cyc == cur["end"] + 1:
            cur["end"] = cyc
            cur["idx"].append(i)
        else:
            cur = {"label": lab[i], "start": cyc, "end": cyc, "idx": [i]}
            rows.append(cur)

    rev = df["rev"].to_numpy(float)
    ce = df["ce"].to_numpy(float)
    out = []
    first_mean: dict[str, float] = {}
    for k, r in enumerate(rows):
        v = rev[r["idx"]]
        v = v[np.isfinite(v)]
        mean = float(np.mean(v)) if len(v) else np.nan
        rec = None
        if r["label"] in first_mean and first_mean[r["label"]] > 0:
            rec = mean / first_mean[r["label"]] * 100
        first_mean.setdefault(r["label"], mean)
        out.append({
            "段": k + 1, "倍率": r["label"], "起始圈": r["start"], "结束圈": r["end"],
            "圈数": r["end"] - r["start"] + 1,
            "平均可逆容量": mean,
            "标准差": float(np.std(v, ddof=1)) if len(v) > 1 else np.nan,
            "最后一圈容量": float(v[-1]) if len(v) else np.nan,
            "平均库仑效率 (%)": float(np.nanmean(ce[r["idx"]])) if np.isfinite(ce[r["idx"]]).any() else np.nan,
            "相对第一段 (%)": np.nan,
            "恢复率 (%)": rec if rec is not None else np.nan,
        })
    seg = pd.DataFrame(out, columns=["段", "倍率", "起始圈", "结束圈", "圈数", "平均可逆容量", "标准差",
                                     "最后一圈容量", "平均库仑效率 (%)", "相对第一段 (%)", "恢复率 (%)"])
    if len(seg) and seg["平均可逆容量"].iloc[0] > 0:
        seg["相对第一段 (%)"] = seg["平均可逆容量"] / seg["平均可逆容量"].iloc[0] * 100

    is_rate, note = _classify(seg)
    seg.attrs["unit"] = summary.attrs.get("rev_unit", "")
    return RateResult(seg, bool(is_rate), note)


def _classify(seg: pd.DataFrame) -> tuple[bool, str]:
    """是不是倍率测试，以及说明文字。

    倍率只有一种：恒定倍率循环。倍率不止一种时，看最后那一截同倍率的段（“尾段”）和它前面的段：
    前面总共不超过 FORMATION_MAX_CYCLES 圈、而且尾段的圈数更多，算“化成 + 恒定倍率循环”；
    其余都算倍率测试（包括每个倍率只有 1 圈的，和倍率测试之后接长循环的）。"""
    if not len(seg):
        return False, "没有完整的充放电圈。"
    labels = list(seg["倍率"])
    n = [int(x) for x in seg["圈数"]]
    if len(set(labels)) == 1:
        if len(seg) == 1:
            return False, f"全部为 {labels[0]} 循环，不是倍率测试。"
        return False, f"全部为 {labels[0]} 循环（被不完整的圈隔成 {len(seg)} 段），不是倍率测试。"
    skip = len(seg) - 1
    while skip > 0 and labels[skip - 1] == labels[-1]:
        skip -= 1
    lead, tail = sum(n[:skip]), sum(n[skip:])
    if lead <= FORMATION_MAX_CYCLES and tail > lead:
        return False, (f"前 {lead} 圈为化成（{'、'.join(dict.fromkeys(labels[:skip]))}），"
                       f"之后为 {labels[-1]} 恒定倍率循环，不是倍率测试。")
    return True, f"识别为倍率测试：{len(seg)} 段，倍率 {'、'.join(dict.fromkeys(labels))}。"
