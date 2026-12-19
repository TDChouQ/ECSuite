# -*- coding: utf-8 -*-
"""
辰华（CHI）电化学工作站文本文件读取与转换。

- parse_chi_header(path)          解析 CHI 文本文件表头（日期、方法、型号、实验参数）
- read_chi_eis(path)              读取单个 CHI 交流阻抗（A.C. Impedance）txt
- read_chi_cv(path)               读取单个 CHI 循环伏安（Cyclic Voltammetry）txt
- split_sweeps(E)                 按扫描方向拐点切分半圈（抗噪、忽略零步长、顶点归属相邻两段）
- chi_cv_to_segments(path)        将 CHI CV 合并为整圈 Segment 列表（可直接送入 cv 写出流程）
- load_chi_eis_folder(folder)     读取 CHI 原位 EIS 文件夹并转为 eis_split.Segment 列表
"""
from datetime import datetime
import math
import re
from pathlib import Path
from typing import Optional

import numpy as np
import pandas as pd

from . import eis_split
from .readers import decode_text

_FLOAT_KEY_MAP = {
    "init e (v)": "init_e",
    "high e (v)": "high_e",
    "low e (v)": "low_e",
    "scan rate (v/s)": "scan_rate",
    "segment": "segments",
    "sample interval (v)": "sample_interval",
    "sample interval (sec)": "sample_interval",
    "quiet time (sec)": "quiet_time",
    "high frequency (hz)": "high_freq",
    "low frequency (hz)": "low_freq",
    "amplitude (v)": "amplitude",
}

_DATE_FORMATS = (
    "%b %d, %Y %H:%M:%S",
    "%B %d, %Y %H:%M:%S",
    "%b %d %Y %H:%M:%S",
    "%B %d %Y %H:%M:%S",
    "%Y-%m-%d %H:%M:%S",
    "%Y/%m/%d %H:%M:%S",
    "%m/%d/%Y %H:%M:%S",
)

_E_ORDER_RE = re.compile(r"^E(\d+)_", re.IGNORECASE)
_TAG_RE = re.compile(r"^(?:E\d+_)?(OCP|(FD|FC|D|C)(N?)(\d+))$", re.IGNORECASE)
_NATURAL_RE = re.compile(r"(\d+)")


def _natural_key(name: str):
    parts = _NATURAL_RE.split(name.lower())
    return [int(p) if p.isdigit() else p for p in parts]


def _parse_chi_datetime(line: str) -> Optional[datetime]:
    s = re.sub(r"\s+", " ", line.strip())
    if not s:
        return None
    # 处理 "Oct. 28, 2024 19:30:57" / "Sept. 5, 2025 09:00:00"
    s_norm = re.sub(r"^Sept\.", "Sep", s)
    s_norm = re.sub(r"^([A-Za-z]+)\.", r"\1", s_norm)
    for fmt in _DATE_FORMATS:
        try:
            return datetime.strptime(s_norm, fmt)
        except ValueError:
            continue
    return None


def _is_table_header_line(line: str) -> bool:
    s = line.strip().lower()
    if "," not in s:
        return False
    return (
        ("freq/" in s and "z'" in s)
        or ("potential/" in s and "current/" in s)
        or ("time/" in s and ("potential/" in s or "current/" in s))
    )


def _find_data_header(lines: list[str]) -> tuple[int, list[str]]:
    """返回 (表头行下标, 切分后的列名列表)；未找到时返回 (-1, [])。"""
    for idx, raw in enumerate(lines):
        if _is_table_header_line(raw):
            cols = [c.strip() for c in raw.split(",")]
            return idx, cols
    return -1, []


def parse_chi_header(path) -> dict:
    """
    解析 CHI 文本文件头信息。

    返回 dict，至少包含 datetime、technique、model、extra；
    若文件中有对应参数，还包含 float 类型的 init_e、high_e、low_e、scan_rate、
    segments、sample_interval、quiet_time、high_freq、low_freq、amplitude，
    以及字符串 init_pn（"P" / "N"）。
    """
    lines = decode_text(path).splitlines()
    header: dict = {
        "datetime": None,
        "technique": None,
        "model": None,
        "extra": {},
    }
    if not lines:
        return header

    header["datetime"] = _parse_chi_datetime(lines[0])
    if len(lines) >= 2 and lines[1].strip():
        header["technique"] = lines[1].strip()

    for raw in lines[2:]:
        line = raw.strip()
        if not line:
            continue
        if line == "Results:" or line.startswith("Results:") or _is_table_header_line(line):
            break

        if line.startswith("Instrument Model:"):
            header["model"] = line.split(":", 1)[1].strip() or None
            continue

        if "=" in line:
            k_raw, v_raw = line.split("=", 1)
            key = re.sub(r"\s+", " ", k_raw.strip())
            val = v_raw.strip()
            k_low = key.lower()
            if k_low in _FLOAT_KEY_MAP:
                try:
                    header[_FLOAT_KEY_MAP[k_low]] = float(val)
                except ValueError:
                    header["extra"][key] = val
            elif k_low == "init p/n":
                pn = val.upper()
                if pn in ("P", "N"):
                    header["init_pn"] = pn
                else:
                    header["extra"][key] = val
            else:
                header["extra"][key] = val
        elif ":" in line:
            k_raw, v_raw = line.split(":", 1)
            header["extra"][k_raw.strip()] = v_raw.strip()
        else:
            header["extra"][line] = ""

    return header


def _parse_numeric_rows(lines: list[str], start_idx: int, n_cols: int) -> list[list[float]]:
    rows = []
    for raw in lines[start_idx:]:
        s = raw.strip()
        if not s:
            continue
        parts = [p.strip() for p in s.split(",")]
        if len(parts) < n_cols:
            continue
        try:
            nums = [float(parts[i]) for i in range(n_cols)]
        except ValueError:
            continue
        rows.append(nums)
    return rows


def read_chi_eis(path) -> tuple[dict, pd.DataFrame]:
    """
    读取单个 CHI 交流阻抗（A.C. Impedance）txt 文件。
    返回 (header, DataFrame[Freq, Zre, Zim])，保留原文件 Z'' 符号（通常为负），丢弃 Z 与 Phase。
    """
    p = Path(path)
    lines = decode_text(p).splitlines()
    header = parse_chi_header(p)
    h_idx, cols = _find_data_header(lines)
    if h_idx < 0:
        raise ValueError(f"未在 CHI EIS 文件 {p.name} 中找到数据表头（Freq/Hz, Z'/ohm, Z\"/ohm）。")

    low_cols = [c.lower() for c in cols]
    try:
        i_freq = next(i for i, c in enumerate(low_cols) if "freq" in c)
        i_zre = next(i for i, c in enumerate(low_cols) if "z'" in c or "zre" in c)
        i_zim = next(i for i, c in enumerate(low_cols) if 'z"' in c or "zim" in c)
    except StopIteration:
        raise ValueError(f"CHI EIS 文件 {p.name} 缺少必要的阻抗列（Freq/Z'/Z\"）：{cols}")

    need = max(i_freq, i_zre, i_zim) + 1
    raw_rows = _parse_numeric_rows(lines, h_idx + 1, need)
    if not raw_rows:
        raise ValueError(f"CHI EIS 文件 {p.name} 中没有有效数据行。")

    arr = np.asarray(raw_rows, dtype=float)
    df = pd.DataFrame({
        "Freq": arr[:, i_freq],
        "Zre": arr[:, i_zre],
        "Zim": arr[:, i_zim],
    })
    return header, df


def read_chi_cv(path) -> tuple[dict, pd.DataFrame]:
    """
    读取单个 CHI 循环伏安（Cyclic Voltammetry）txt 文件。
    返回 (header, DataFrame[E, I])。
    """
    p = Path(path)
    lines = decode_text(p).splitlines()
    header = parse_chi_header(p)
    h_idx, cols = _find_data_header(lines)
    if h_idx < 0:
        raise ValueError(f"未在 CHI CV 文件 {p.name} 中找到数据表头（Potential/V, Current/A）。")

    low_cols = [c.lower() for c in cols]
    try:
        i_e = next(i for i, c in enumerate(low_cols) if "potential" in c or c.startswith("e/"))
        i_i = next(i for i, c in enumerate(low_cols) if "current" in c or c.startswith("i/"))
    except StopIteration:
        raise ValueError(f"CHI CV 文件 {p.name} 缺少电位或电流列：{cols}")

    need = max(i_e, i_i) + 1
    raw_rows = _parse_numeric_rows(lines, h_idx + 1, need)
    if not raw_rows:
        raise ValueError(f"CHI CV 文件 {p.name} 中没有有效数据行。")

    arr = np.asarray(raw_rows, dtype=float)
    df = pd.DataFrame({
        "E": arr[:, i_e],
        "I": arr[:, i_i],
    })
    return header, df


def split_sweeps(E, min_persist: int = 3) -> list[tuple[int, int]]:
    """
    按电位扫描方向反转点切分半圈，返回 Python 半开区间列表 [(start, end), ...]。

    规则：
    - 忽略零步长（dE == 0，包括重复顶点）；
    - 新方向必须连续保持 >= min_persist（默认 3）个非零步长才视为真正反转，以过滤噪声毛刺；
    - 反转顶点同时属于相邻两段（前一段结束于 vertex，后一段起始于 vertex，即 prev_end - 1 == next_start）。
    """
    arr = np.asarray(E, dtype=float)
    n = len(arr)
    if n == 0:
        return []
    if n < 2:
        return [(0, n)]

    dE = np.diff(arr)
    nz_indices = np.flatnonzero(dE != 0.0)
    if len(nz_indices) == 0:
        return [(0, n)]

    # 对非零步长的符号做游程编码：[(sign, first_diff_idx, count), ...]
    runs: list[tuple[int, int, int]] = []
    for idx in nz_indices:
        s = 1 if dE[idx] > 0 else -1
        if runs and runs[-1][0] == s:
            prev_s, prev_start, prev_cnt = runs[-1]
            runs[-1] = (prev_s, prev_start, prev_cnt + 1)
        else:
            runs.append((s, int(idx), 1))

    # 用第一个持续 >= min_persist 步的游程确定初始扫描方向
    cur_dir = 0
    start_run = 0
    for r_idx, (s, _, cnt) in enumerate(runs):
        if cnt >= min_persist:
            cur_dir = s
            start_run = r_idx + 1
            break

    if cur_dir == 0:
        return [(0, n)]

    reversals: list[int] = []
    for s, first_idx, cnt in runs[start_run:]:
        if s != cur_dir and cnt >= min_persist:
            reversals.append(first_idx)
            cur_dir = s

    if not reversals:
        return [(0, n)]

    sweeps: list[tuple[int, int]] = []
    prev_start = 0
    for v in reversals:
        sweeps.append((prev_start, v + 1))
        prev_start = v
    sweeps.append((prev_start, n))
    return sweeps


def chi_cv_to_segments(path, log_fn=print) -> tuple[dict, list[tuple[int, pd.DataFrame]]]:
    """
    读取 CHI CV 文件并按完整循环分组：
    - 每相邻两段半圈（sweeps 1+2, 3+4, ...）合并为一个 Segment（完整一圈）；
    - 若总半圈数为奇数，最后一段单独作为一个 Segment；
    - 若文件头标明了 Segment 数且与检测到的半圈数不一致，仅记录警告不报错。
    返回 (header, [(seg_num, DataFrame[E, I]), ...])。
    """
    p = Path(path)
    header, df = read_chi_cv(p)
    sweeps = split_sweeps(df["E"].to_numpy())

    hdr_seg = header.get("segments")
    if hdr_seg is not None:
        expected = int(round(hdr_seg))
        if expected != len(sweeps):
            log_fn(
                f"警告：{p.name} 表头 Segment = {expected}，实际检测到 {len(sweeps)} 段半圈扫描，按实际拐点切分。"
            )

    segments: list[tuple[int, pd.DataFrame]] = []
    for seg_idx, k in enumerate(range(0, len(sweeps), 2), start=1):
        s1_start, s1_end = sweeps[k]
        if k + 1 < len(sweeps):
            _, s2_end = sweeps[k + 1]
            seg_df = df.iloc[s1_start:s2_end].reset_index(drop=True)
        else:
            seg_df = df.iloc[s1_start:s1_end].reset_index(drop=True)
        segments.append((seg_idx, seg_df))

    return header, segments


def _parse_eis_tag(stem: str) -> tuple[Optional[str], Optional[float], Optional[str]]:
    """
    解析文件名中的电位/分组标签，返回 (tag_kind, voltage_or_None, group_or_None)。
    支持正/负电位：E01_OCP、E04_FD2500、E06_FC4500、E10_C3000、E30_D4000、E12_DN500、E04_FCN100。
    """
    m = _TAG_RE.match(stem)
    if not m:
        return None, None, None
    full_tag = m.group(1).upper()
    if full_tag == "OCP":
        return "OCP", None, "initial"
    prefix = m.group(2).upper()
    is_neg = bool(m.group(3))
    mv = int(m.group(4))
    v = (-mv if is_neg else mv) / 1000.0
    if prefix in ("FD", "FC"):
        return prefix, v, "initial"
    if prefix == "D":
        return "D", v, "discharge"
    if prefix == "C":
        return "C", v, "charge"
    return None, None, None


def _keyword_group(stem: str) -> Optional[str]:
    """无标准 E{nn}_TAG 时按文件名关键词推断分组（先判断 discharge/dis，再判断 charge/chg）。"""
    low = stem.lower()
    if "ocp" in low:
        return "initial"
    if "discharge" in low or "dis" in low:
        return "discharge"
    if "charge" in low or "chg" in low:
        return "charge"
    return None


def load_chi_eis_folder(
    folder,
    initial_count: int = 2,
    log_fn=print,
    direction: str = "auto",
    prev_voltage=None,
) -> list[eis_split.Segment]:
    """
    读取文件夹内的 CHI 交流阻抗（A.C. Impedance）txt 文件，返回 eis_split.Segment 列表。

    排序优先级：
    1. 全部 EIS 文件名均匹配 ^E(\\d+)_ → 按该序号升序；
    2. 否则全部有表头 datetime → 按时间升序；
    3. 否则按文件名自然排序。

    direction 不是 "auto" 时，没有标准标签（E03_D500 这类）的谱按它分组；有标准标签的仍以标签为准。
    """
    folder = Path(folder)
    if not folder.is_dir():
        raise FileNotFoundError(f"文件夹不存在：{folder}")

    entries = []
    for p in sorted(folder.glob("*.txt"), key=lambda x: _natural_key(x.name)):
        try:
            header = parse_chi_header(p)
        except Exception as e:
            log_fn(f"跳过无法读取的文件 {p.name}：{e}")
            continue
        tech = header.get("technique")
        if tech != "A.C. Impedance":
            log_fn(f"跳过非交流阻抗文件：{p.name}（方法：{tech or '未知'}）")
            continue
        try:
            header, df = read_chi_eis(p)
        except Exception as e:
            log_fn(f"跳过解析失败的 EIS 文件 {p.name}：{e}")
            continue
        entries.append((p, header, df))

    if not entries:
        log_fn(f"文件夹 {folder.name} 中未找到有效的 CHI 交流阻抗（A.C. Impedance）文件。")
        return []

    # 排序
    order_matches = [_E_ORDER_RE.match(p.stem) for p, _, _ in entries]
    if all(m is not None for m in order_matches):
        entries = [
            e for _, e in sorted(
                zip(order_matches, entries),
                key=lambda x: (int(x[0].group(1)), _natural_key(x[1][0].name)),
            )
        ]
    elif all(h.get("datetime") is not None for _, h, _ in entries):
        entries.sort(key=lambda x: (x[1]["datetime"], _natural_key(x[0].name)))
    else:
        entries.sort(key=lambda x: _natural_key(x[0].name))

    # 提取电压与分组（优先级：标准 E{nn}_TAG → 文件名关键词 → 电位单调性分类）
    valid = []
    used_methods: set[str] = set()
    for p, header, df in entries:
        tag_kind, tag_v, tag_group = _parse_eis_tag(p.stem)
        if tag_v is not None:
            v = tag_v
        else:
            raw_v = header.get("init_e")
            if raw_v is None or not math.isfinite(float(raw_v)):
                log_fn(f"跳过 {p.name}：无法获取电位（文件名无电位标签且表头缺少 Init E）")
                continue
            v = float(raw_v)

        if tag_group is not None:
            resolved_group = tag_group
            used_methods.add("文件名标签")
        else:
            kw_group = _keyword_group(p.stem)
            if direction != "auto" and kw_group != "initial":
                kw_group = None                    # 用户指定了方向，不再按文件名猜
            if kw_group is not None:
                resolved_group = kw_group
                used_methods.add("文件名关键词")
            else:
                resolved_group = None

        data = df.copy()
        data["E"] = v
        valid.append((p, data, v, resolved_group))

    if not valid:
        log_fn("未获取到任何带有效电位的 CHI EIS 数据段。")
        return []

    voltages = [x[2] for x in valid]
    if any(x[3] is None for x in valid):
        fallback_groups = eis_split.classify_segments_monotonic(voltages, initial_count, direction=direction,
                                                                prev_voltage=prev_voltage)
        used_methods.add(f"电位单调性（初始段数={initial_count}）" if direction == "auto"
                         else f"手动指定（{direction}，初始段数={initial_count}）")
    else:
        fallback_groups = [None] * len(valid)

    log_fn("分组方式：" + " + ".join(sorted(used_methods)))
    if direction != "auto":
        other = sorted({x[3] for x in valid if x[3] not in (None, "initial", direction)})
        if other:
            log_fn(f"注意：有的文件名标签是 {'、'.join(other)}，和所选的 {direction} 不一致，这些谱以文件名标签为准。")

    name_count: dict[tuple[str, str], int] = {}
    segments: list[eis_split.Segment] = []
    for idx, ((p, data, v, tag_group), fb_group) in enumerate(zip(valid, fallback_groups), start=1):
        group = tag_group if tag_group is not None else fb_group
        stem = f"{v:.4f}"
        key = (group, stem)
        cnt = name_count.get(key, 0)
        name_count[key] = cnt + 1
        fname = stem if cnt == 0 else f"{stem}_{cnt}"
        segments.append(
            eis_split.Segment(
                index=idx,
                sheet=p.name,
                seg_num=f"{idx:03d}",
                data=data,
                voltage=v,
                group=group,
                fname=fname,
            )
        )

    return segments
