# -*- coding: utf-8 -*-
"""倍率识别：每个充放电工步的倍率 → 每圈标签 → 连续同标签的圈合成“段”。"""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import pandas as pd

from .model import CellData

COMMON_RATES = (0.02, 0.05, 0.1, 0.2, 0.25, 0.33, 0.5, 1, 2, 3, 4, 5, 10, 20)
SNAP_TOL = 0.05
FORMATION_MAX_CYCLES = 3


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


def step_rates(cell: CellData, settings=None) -> list[StepRate | None]:
    """每个充放电工步的倍率；静置等工步为 None。"""
    mass = getattr(settings, "mass_g", None) or cell.mass_g
    nominal = getattr(settings, "nominal_mAh_g", None) or cell.nominal_mAh_g
    out: list[StepRate | None] = []
    for s in cell.steps:
        if s.kind not in ("charge", "discharge") or s.first_row < 0:
            out.append(None)
            continue
        if s.set_rate_C:
            out.append(StepRate(snap_rate(s.set_rate_C), "C", "program"))
            continue
        i = np.abs(cell.current_mA[s.first_row:s.last_row + 1])
        i = i[i > 0]
        if not len(i):
            out.append(None)
            continue
        # 恒流段电流：取上四分位附近（恒流恒压工步里恒压段电流会衰减）
        cur = float(np.percentile(i, 75))
        if mass and nominal:
            out.append(StepRate(snap_rate(cur / (mass * nominal)), "C", "current"))
        elif mass:
            out.append(StepRate(_sig(cur / mass, 3), "mA/g", "current"))
        else:
            out.append(StepRate(_sig(cur, 3), "mA", "current"))
    return out


def cycle_rate_labels(cell: CellData, rates: list[StepRate | None]) -> tuple[list[str], list[str], list[str]]:
    """每圈的充电倍率、放电倍率、合并标签（相同时只写一个，不同时“充x/放y”）。"""
    n = cell.n_cycles
    lab_c, lab_d = [""] * n, [""] * n
    for s, r in zip(cell.steps, rates):
        if r is None:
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

    # 是否倍率测试：去掉开头总共 ≤3 圈的“化成”段后，仍有 ≥2 段
    skip, acc = 0, 0
    while skip < len(seg) - 1 and acc + int(seg["圈数"].iloc[skip]) <= FORMATION_MAX_CYCLES:
        acc += int(seg["圈数"].iloc[skip])
        skip += 1
    rest = seg.iloc[skip:]
    is_rate = len(rest) >= 2 and rest["倍率"].nunique() >= 2
    if is_rate:
        note = f"识别为倍率测试：{len(seg)} 段，倍率 {'、'.join(dict.fromkeys(seg['倍率']))}。"
    elif len(seg) >= 2:
        note = f"前 {acc} 圈为化成（{'、'.join(dict.fromkeys(seg['倍率'].iloc[:skip]))}），之后为恒定倍率循环，不是倍率测试。"
    elif len(seg) == 1:
        note = f"全部为 {seg['倍率'].iloc[0]} 循环，不是倍率测试。"
    else:
        note = "没有完整的充放电圈。"
    seg.attrs["unit"] = summary.attrs.get("rev_unit", "")
    return RateResult(seg, bool(is_rate), note)
