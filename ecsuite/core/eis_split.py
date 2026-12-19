# -*- coding: utf-8 -*-
"""
原位 EIS 分段（原 ECTools 的 EIS_Splitter 逻辑，不依赖界面）。

- collect_segments()  读取东华工作站导出的原位 EIS Excel，分段、识别表头、按电位分类
- collect_sources()   分几次测的数据（如先测活化 + 放电，再测充电）：按顺序读几个文件，合并成一套分段结果
- split_and_zip()     与原版完全相同的 ZIP 导出（签名、文件名、内容都不变）
- export_for_drt()    新增：把分段结果导出成 DRT 可直接读取的文件夹（联动用）
"""
import json
import re
import zipfile
from dataclasses import dataclass
from io import StringIO
from pathlib import Path
from typing import Optional

import numpy as np
import pandas as pd

from .readers import read_sheets

GROUPS = ("initial", "charge", "discharge")
# 一个文件里（除初始段外）测的是什么：自动判断 / 只有充电 / 只有放电 / 全部是活化、开路等初始谱
DIRECTIONS = ("auto", "charge", "discharge", "initial")
MANIFEST_NAME = "drt_manifest.json"

SEGMENT_REGEXES = [
    re.compile(r"segment\s*\d+\s*\(.*eis.*\)", re.IGNORECASE),
    re.compile(r"segment\s*\d+", re.IGNORECASE),
]

# 表头关键字（用于自动识别表头行）
HEADER_CANDIDATES = [
    # 时间
    "time",
    "t / s",
    "t/s",
    "时间",
    # 频率
    "freq",
    "frequency",
    "freq(Hz)",
    "频率",
    # 实部
    "zre",
    "z're",
    "z'",
    "real",
    "实部",
    # 虚部
    "zim",
    'z"',
    'z"im',
    "imag",
    "imaginary",
    "虚部",
    "-zim",
    # 电位
    "e(v)", "e / v", "e/v", "电位", "电压", "v",
]


def is_marker_in_row(vals):
    """
    判断该行是否包含 Segment 标记（任意单元格命中正则）
    """
    for v in vals:
        if pd.isna(v):
            continue
        s = str(v)
        for rgx in SEGMENT_REGEXES:
            if rgx.search(s):
                return True
    return False


def find_segment_starts(df_raw: pd.DataFrame):
    """
    在整张 sheet（无表头）中查找 Segment 起始行，返回列表：
    [(row_index, "001"), (row_index, "002"), ...]
    """
    starts = []
    seg_idx = 1
    for i in range(len(df_raw)):
        row_vals = df_raw.iloc[i].tolist()
        if is_marker_in_row(row_vals):
            seg_num = f"{seg_idx:03d}"
            starts.append((i, seg_num))
            seg_idx += 1
    return starts


def detect_header_row(df_block: pd.DataFrame, search_rows: int = 30) -> int:
    """
    在某个块内自动检测表头行：
    - 对前 search_rows 行打分，出现 HEADER_CANDIDATES 关键字越多得分越高
    - 若最高分 >= 2，则选择该行为表头
    - 否则选第一个非全空行
    """
    n = min(search_rows, len(df_block))
    best_score = -1
    best_idx = 0

    for idx in range(n):
        row = df_block.iloc[idx]
        score = 0
        for v in row:
            if pd.isna(v):
                continue
            s = str(v).strip().lower()
            if not s:
                continue
            for key in HEADER_CANDIDATES:
                if key in s.lower():
                    score += 1
        if score > best_score:
            best_score = score
            best_idx = idx

    # 得分不足，退回到第一个非全空行
    if best_score < 2:
        for idx in range(n):
            if not df_block.iloc[idx].isna().all():
                return idx
        return 0
    return best_idx



# ----------------------------------------------------------------------
# 列名标准化 / 数值转换
# ----------------------------------------------------------------------
def normalize_column_names(df: pd.DataFrame) -> pd.DataFrame:
    """
    将各种乱七八糟的列名统一映射到：
    Freq, Zre, Zim, -Zim, E, Time 等
    """
    new_cols = []
    for col in df.columns:
        c = str(col).strip()
        cl = c.lower()

        # 时间
        if any(k in cl for k in ("time", "时间", "t / s", "t/s")):
            new_cols.append("Time")
            continue

        # 频率
        if "freq" in cl or "frequency" in cl or "频率" in cl:
            new_cols.append("Freq")
            continue

        # 实部
        if "zre" in cl or "z'" in cl or "real" in cl or "实部" in cl:
            new_cols.append("Zre")
            continue

        # -Zim（需在 Zim 之前判断）
        if "-zim" in cl:
            new_cols.append("-Zim")
            continue

        # 虚部
        if "zim" in cl or 'z"' in cl or "imag" in cl or "虚部" in cl:
            new_cols.append("Zim")
            continue

        # 电位
        if any(k in cl for k in ("e(v)", "e / v", "e/v", "电位", "电压")) or cl == "v":
            new_cols.append("E")
            continue

        new_cols.append(c)

    df = df.copy()
    df.columns = new_cols
    return df


def coerce_numeric(df: pd.DataFrame) -> pd.DataFrame:
    """
    尝试将常见数值列转为浮点数
    """
    df = df.copy()
    for col in ("Time", "Freq", "Zre", "Zim", "-Zim", "E"):
        if col in df.columns:
            df[col] = pd.to_numeric(df[col], errors="coerce")
    return df


def nominal_voltage(df_block: pd.DataFrame) -> str:
    """
    对某个段，基于 E 列计算名义电位，返回形如 "3.7540V" 或 "E_unknown"
    """
    if "E" not in df_block.columns:
        return "E_unknown"
    s = df_block["E"].dropna()
    if s.empty:
        return "E_unknown"
    med = float(s.median())
    return f"{med:.4f}V"


def to_three_cols_no_header(df: pd.DataFrame):
    """
    从标准化后的 df 中抽取三列：
    Freq(Hz), Zre(Ω), Zim(Ω)
    若列不齐全，则返回 (原df, False)
    """
    if "Freq" not in df.columns:
        return df, False
    if "Zre" not in df.columns:
        return df, False

    df2 = pd.DataFrame()
    df2["Freq(Hz)"] = df["Freq"]

    df2["Zre(Ω)"] = df["Zre"]

    if "Zim" in df.columns:
        df2["Zim(Ω)"] = df["Zim"]
    elif "-Zim" in df.columns:
        # 原始数据给的是 -Zim，取反得到 Zim
        df2["Zim(Ω)"] = -df["-Zim"]
    else:
        return df, False

    return df2, True



# ----------------------------------------------------------------------
# 分类：initial / charge / discharge
# ----------------------------------------------------------------------
def classify_segments_monotonic(voltages, initial_count: int, eps: float = 1e-6, direction: str = "auto",
                                prev_voltage=None):
    """
    输入：电位数组 voltages（float 列表），和 initial_count（前 N 段视为 initial）
    输出：与 voltages 等长的标签列表：
    "initial" / "charge" / "discharge"

    逻辑：
    1. 前 initial_count 段 → "initial"
    2. 取剩余序列 rest，计算 diff，去掉小抖动（|diff| < eps → 0）
    3. 按符号寻找趋势及唯一拐点，将剩余段划分为 charge / discharge
    4. 没有拐点说明只测了一个方向，剩余段全部归为这个方向
       （原版在这种情况下对半分成 charge / discharge，会把一半谱标错，这里不沿用）

    direction 不是 "auto" 时由用户指定：剩余段全部归为该方向（"initial" 表示全部是初始谱）。
    prev_voltage：只剩一段、看不出趋势时，和它比较来判断方向（前一段或前一个文件最后的电位）。
    """
    if direction not in DIRECTIONS:
        raise ValueError(f"direction 必须是 {DIRECTIONS} 之一")
    n = len(voltages)
    if n == 0:
        return []
    if direction != "auto":
        k = min(initial_count, n)
        return ["initial"] * k + [direction] * (n - k)

    labels = ["initial"] * min(initial_count, n)

    if n <= initial_count:
        # 全部都是 initial
        return labels + ["initial"] * (n - len(labels))

    rest = voltages[initial_count:]
    diff = np.diff(rest)
    diff[np.abs(diff) < eps] = 0.0

    # 初始趋势：第一个非零差分的符号
    trend = 0
    for d in diff:
        if d > 0:
            trend = 1
            break
        elif d < 0:
            trend = -1
            break

    if trend == 0:
        # 差分全为 0（或只有一段）：和前一段的电位比较
        ref = voltages[initial_count - 1] if initial_count > 0 else prev_voltage
        if ref is not None and rest[0] > ref + eps:
            trend = 1
        elif ref is not None and rest[0] < ref - eps:
            trend = -1
        else:
            # 完全不变，默认按充电处理
            trend = 1

    # 寻找第一个拐点（符号改变的位置）
    first_change_idx = None
    last_sign = np.sign(diff[0]) if len(diff) > 0 else 0
    for i in range(1, len(diff)):
        s = np.sign(diff[i])
        if s == 0:
            continue
        if last_sign == 0:
            last_sign = s
            continue
        if s != last_sign:
            first_change_idx = i
            break

    labels_rest = []
    if first_change_idx is None:
        # 没有拐点：只测了一个方向
        labels_rest = ["charge" if trend == 1 else "discharge"] * len(rest)
    else:
        # 拐点之前（含）为初始趋势，之后为反向
        for i in range(len(rest)):
            if i <= first_change_idx:
                labels_rest.append("charge" if trend == 1 else "discharge")
            else:
                labels_rest.append("discharge" if trend == 1 else "charge")

    return labels + labels_rest


# ----------------------------------------------------------------------
# 读取 + 分段 + 分类（原 split_and_zip 的前半部分，逻辑不变）
# ----------------------------------------------------------------------
@dataclass
class Segment:
    index: int            # 全局序号（测量顺序，从 1 开始）
    sheet: str
    seg_num: str          # 工作表内的 Segment 编号，如 "003"
    data: pd.DataFrame    # 标准化列名后的全部列
    voltage: float        # 名义电位（E 列中位数）
    group: str            # initial / charge / discharge
    fname: str            # ZIP 内的文件名（不含扩展名），如 "3.8500" 或 "3.8500_1"


def _finish_names(segments):
    """按分组和电位重新排文件名：同组同电位的第二个起加 _1、_2…"""
    name_count = {}
    for seg in segments:
        stem = f"{seg.voltage:.4f}"
        key = (seg.group, stem)
        cnt = name_count.get(key, 0)
        name_count[key] = cnt + 1
        seg.fname = stem if cnt == 0 else f"{stem}_{cnt}"


def one_direction_note(groups):
    """除初始段外只有一个方向时返回一句说明，否则返回空字符串。"""
    rest = {g for g in groups if g != "initial"}
    if len(rest) != 1:
        return ""
    n = sum(1 for g in groups if g != "initial")
    name = {"charge": "充电（charge）", "discharge": "放电（discharge）"}[rest.pop()]
    return f"除初始段外的 {n} 段只有一个方向，全部归为{name}"


def collect_segments(input_path, initial_count: int = 2, log_fn=print, direction: str = "auto", prev_voltage=None):
    """读取数据文件（.xlsx/.xls/.txt/.csv），返回按测量顺序排列的 Segment 列表（没有有效数据段时返回空列表）。"""
    sheets = read_sheets(input_path)
    all_segments = []

    # 逐个工作表处理
    for sheet, df_raw in sheets.items():
        if df_raw is None or df_raw.empty:
            log_fn(f"[{sheet}] 空工作表，跳过")
            continue

        starts = find_segment_starts(df_raw)
        if not starts:
            log_fn(f"[{sheet}] 未检测到 Segment 标记，跳过")
            continue

        # 计算每段的行范围 [st, ed)
        ranges = []
        for i, (start_row, seg_num) in enumerate(starts):
            st = start_row + 1
            ed = starts[i + 1][0] if i + 1 < len(starts) else len(df_raw)
            if st < ed:
                ranges.append((st, ed, seg_num))

        for st, ed, seg_num in ranges:
            raw_block = df_raw.iloc[st:ed].copy()

            # 去掉块内残留的 Segment 标记行和全空行
            mask_marker = raw_block.apply(lambda r: is_marker_in_row(r.tolist()), axis=1)
            raw_block = raw_block[~mask_marker].dropna(how="all")
            if raw_block.empty:
                log_fn(f"[{sheet}] seg{seg_num}: 空块，跳过")
                continue

            # 识别表头
            h_idx = detect_header_row(raw_block, search_rows=30)
            header_row = raw_block.iloc[h_idx].tolist()
            header = [
                (
                    "Unnamed"
                    if str(x).strip() == "" or str(x).lower().startswith("unnamed")
                    else str(x)
                )
                for x in header_row
            ]

            data = raw_block.iloc[h_idx + 1:].reset_index(drop=True)
            data.columns = header[: len(data.columns)]
            data = data.dropna(how="all")
            if data.empty:
                log_fn(f"[{sheet}] seg{seg_num}: 仅表头/无数据，跳过")
                continue

            data = normalize_column_names(data)
            data = coerce_numeric(data)

            voltage = nominal_voltage(data)
            if voltage.startswith("E_unknown"):
                log_fn(f"[{sheet}] seg{seg_num}: 无法计算电位（缺少 E 列），跳过该段")
                continue

            try:
                v_num = float(voltage.replace("V", ""))
            except Exception:
                log_fn(f"[{sheet}] seg{seg_num}: 电位解析失败：{voltage}")
                continue

            all_segments.append((sheet, seg_num, data, v_num))

    if not all_segments:
        log_fn("未检测到任何有效数据段")
        return []

    # 分类
    voltages = [x[3] for x in all_segments]
    dirs = classify_segments_monotonic(voltages, initial_count, direction=direction, prev_voltage=prev_voltage)
    note = one_direction_note(dirs)
    if note:
        log_fn(note)

    segments = [Segment(idx, sheet, seg_num, data, v_num, subdir, "")
                for idx, ((sheet, seg_num, data, v_num), subdir) in enumerate(zip(all_segments, dirs), start=1)]
    _finish_names(segments)
    return segments


# ----------------------------------------------------------------------
# 分几次测的数据：按顺序合并
# ----------------------------------------------------------------------
@dataclass
class SplitSource:
    """分几次测时的一份数据。"""
    path: str                   # 东华：数据文件；辰华：数据文件夹
    initial_count: int = 0      # 这一份开头有几段是活化 / 开路等初始谱
    direction: str = "auto"     # 见 DIRECTIONS


def collect_sources(sources, is_chi: bool = False, log_fn=print):
    """
    按给定的先后顺序读取几份数据，合并成一套 Segment：序号接着往下排，同组同电位的文件名依次加 _1、_2…
    每份单独分组（初始段数、方向各自设定）。某一份读不出谱时抛 ValueError，不会悄悄漏掉。
    """
    merged, prev = [], None
    for k, src in enumerate(sources, start=1):
        p = Path(src.path)
        log_fn(f"—— 第 {k} 份：{p.name} ——")
        if is_chi:
            from . import chi_io
            segs = chi_io.load_chi_eis_folder(p, src.initial_count, log_fn, direction=src.direction,
                                              prev_voltage=prev)
        else:
            segs = collect_segments(p, src.initial_count, log_fn, direction=src.direction, prev_voltage=prev)
        if not segs:
            raise ValueError(f"第 {k} 份数据（{p.name}）里没有识别到有效的 EIS 段，没有合并。")
        c = group_counts(segs)
        log_fn(f"第 {k} 份共 {len(segs)} 段：initial {c['initial']} / charge {c['charge']} / discharge {c['discharge']}")
        prev = segs[-1].voltage
        for seg in segs:
            seg.sheet = f"{p.name}/{seg.sheet}"          # 汇总表里看得出来自哪一份
        merged.extend(segs)
    for i, seg in enumerate(merged, start=1):
        seg.index = i
    _finish_names(merged)
    return merged


def group_counts(segments):
    return {g: sum(1 for s in segments if s.group == g) for g in GROUPS}


# ----------------------------------------------------------------------
# 核心：拆分并打包（输出与原版逐字节一致）
# ----------------------------------------------------------------------
def write_split_zip(
    segments,
    zip_path,
    log_fn=print,
    only_three: bool = False,
    freq_threshold: float = 0.1,
    enable_freq_filter: bool = True,
    enable_no_freq_neg_zim: bool = True,
):
    """把已分好的 segments 写成 ZIP，返回写入的 txt 数量。"""
    written = 0
    summary_records = []

    # 阈值标签，例如 0.1 -> "0p1"
    th_label = f"{freq_threshold:g}".replace(".", "p")

    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for seg in segments:
            idx, sheet, seg_num, data, v_num = seg.index, seg.sheet, seg.seg_num, seg.data, seg.voltage
            subdir, fname = seg.group, seg.fname

            # 主文件
            arcname = f"{subdir}/{fname}.txt"

            if only_three:
                # 三列、无表头
                small_df, ok = to_three_cols_no_header(data)
                if ok:
                    # 1) 标准三列
                    content = small_df.to_csv(sep="\t", index=False, header=False)
                    zf.writestr(arcname, content.encode("utf-8"))
                    written += 1
                    log_fn(f"写入：{arcname}")

                    # 2) 额外导出：Freq >= 阈值
                    if enable_freq_filter:
                        try:
                            freq_col = "Freq(Hz)"
                            if freq_col in small_df.columns:
                                df_filt = small_df[
                                    small_df[freq_col] >= float(freq_threshold)
                                ]
                                if not df_filt.empty:
                                    subdir_f = f"{subdir}_freq_ge_{th_label}"
                                    arcname_f = f"{subdir_f}/{fname}.txt"
                                    content_f = df_filt.to_csv(
                                        sep="\t", index=False, header=False
                                    )
                                    zf.writestr(arcname_f, content_f.encode("utf-8"))
                                    written += 1
                                    log_fn(f"写入：{arcname_f}")
                        except Exception as e:
                            log_fn(f"频率过滤导出出错（{sheet} seg{seg_num}）：{e}")

                    # 3) 额外导出：去掉 Freq，第三列乘 -1
                    if enable_no_freq_neg_zim:
                        try:
                            df2 = small_df.copy()
                            zim_col = "Zim(Ω)"
                            if zim_col in df2.columns:
                                df2[zim_col] = -pd.to_numeric(
                                    df2[zim_col], errors="coerce"
                                )
                                # 只保留 Zre、-Zim 两列
                                out_cols = [c for c in df2.columns if c != "Freq(Hz)"]
                                df2 = df2[out_cols]
                                subdir_nf = f"{subdir}_noFreq_negZim"
                                arcname_nf = f"{subdir_nf}/{fname}.txt"
                                content_nf = df2.to_csv(
                                    sep="\t", index=False, header=False
                                )
                                zf.writestr(arcname_nf, content_nf.encode("utf-8"))
                                written += 1
                                log_fn(f"写入：{arcname_nf}")
                        except Exception as e:
                            log_fn(f"noFreq_negZim 导出出错（{sheet} seg{seg_num}）：{e}")
                else:
                    # 规整失败，按原始列导出（带表头）
                    content = data.to_csv(sep="\t", index=False)
                    zf.writestr(arcname, content.encode("utf-8"))
                    written += 1
                    log_fn(f"写入：{arcname}（未能规整为三列，按原始列导出）")
            else:
                # 全部列，带表头
                content = data.to_csv(sep="\t", index=False)
                zf.writestr(arcname, content.encode("utf-8"))
                written += 1
                log_fn(f"写入：{arcname}")

            summary_records.append(
                [idx, sheet, seg_num, f"{v_num:.4f}", subdir]
            )

        # 汇总表
        summary_df = pd.DataFrame(
            summary_records, columns=["序号", "工作表", "Segment编号", "电压(V)", "分组"]
        )
        csv_buf = StringIO()
        summary_df.to_csv(csv_buf, index=False, encoding="utf-8-sig")
        zf.writestr("summary.csv", csv_buf.getvalue().encode("utf-8-sig"))
        log_fn("已写入 summary.csv")

    return written


def split_and_zip(
    input_path: Path,
    zip_path: Path,
    log_fn=print,
    only_three: bool = False,
    initial_count: int = 2,
    freq_threshold: float = 0.1,
    enable_freq_filter: bool = True,
    enable_no_freq_neg_zim: bool = True,
):
    """
    与原 ECTools 的 split_and_zip 相同：读取 Excel → 分段分类 → 导出 txt 到 zip。
    返回写入的 txt 数量（没有有效数据段时返回 0，且不生成 zip）。
    """
    segments = collect_segments(input_path, initial_count, log_fn)
    if not segments:
        return 0
    return write_split_zip(segments, zip_path, log_fn, only_three, freq_threshold,
                           enable_freq_filter, enable_no_freq_neg_zim)


# ----------------------------------------------------------------------
# 联动：导出成 DRT 可直接读取的文件夹
# ----------------------------------------------------------------------
ZIM_SIGN_CHOICES = ("auto", "keep", "flip")


def detect_zim_sign(zim_arrays, ratio: float = 0.7) -> str:
    """
    判断虚部的符号约定。DRT 需要物理符号的 Z''（容抗弧为负）。
    若绝大部分点为正，说明数据存的是 -Z''，返回 "flip"；否则返回 "keep"。
    """
    vals = [np.asarray(a, dtype=float) for a in zim_arrays]
    vals = np.concatenate([a[np.isfinite(a)] for a in vals]) if vals else np.array([])
    if vals.size == 0:
        return "keep"
    return "flip" if float((vals > 0).mean()) > ratio else "keep"


def three_col_array(seg: Segment) -> Optional[np.ndarray]:
    """取出一段的 (f, Z', Z'') 数值数组，去掉含空值和 f<=0 的行；列不齐时返回 None。"""
    small_df, ok = to_three_cols_no_header(seg.data)
    if not ok:
        return None
    arr = small_df.apply(pd.to_numeric, errors="coerce").to_numpy(dtype=float)
    arr = arr[np.isfinite(arr).all(axis=1)]
    arr = arr[arr[:, 0] > 0]
    return arr if len(arr) else None


def export_for_drt(segments, out_dir, freq_min=None, zim_sign: str = "auto",
                   source_name: str = "", log_fn=print):
    """
    把分段结果写成 DRT 输入文件夹：
        out_dir/initial|charge|discharge/<序号>_<分组>_<电位>V.txt   三列 f, Z', Z''，无表头，Tab 分隔
        out_dir/summary.csv           序号、电位、分组、文件
        out_dir/drt_manifest.json     供 DRT 页面读取顺序和电位（生成原位汇总图表时使用）
    freq_min：只保留 f >= freq_min 的点（None 表示不过滤）。
    zim_sign："auto" 自动判断 / "keep" 保持 / "flip" 取反。
    返回 dict(out_dir, count, by_group, skipped, zim_sign)。
    """
    if zim_sign not in ZIM_SIGN_CHOICES:
        raise ValueError(f"zim_sign 必须是 {ZIM_SIGN_CHOICES} 之一")
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    arrays, skipped = [], []
    for seg in segments:
        arr = three_col_array(seg)
        if arr is not None and freq_min is not None:
            arr = arr[arr[:, 0] >= float(freq_min)]
        if arr is None or len(arr) < 3:
            skipped.append(seg)
            log_fn(f"跳过 #{seg.index}（{seg.sheet} seg{seg.seg_num}）：无法得到 Freq/Zre/Zim 三列数据")
            continue
        arrays.append((seg, arr))
    if not arrays:
        raise ValueError("没有可用于 DRT 的三列数据（需要 Freq、Zre、Zim 列）。")

    decided = zim_sign
    if zim_sign == "auto":
        decided = detect_zim_sign([a[:, 2] for _, a in arrays])
        log_fn("虚部符号（自动判断）：" + ("数据为 -Z''，已取反后导出" if decided == "flip"
                                   else "数据已是物理符号的 Z''（容抗为负），保持不变"))
    else:
        log_fn("虚部符号：" + ("取反" if decided == "flip" else "保持不变"))

    width = max(3, len(str(max(s.index for s, _ in arrays))))
    items, rows = [], []
    for seg, arr in arrays:
        if decided == "flip":
            arr = arr.copy()
            arr[:, 2] = -arr[:, 2]
        rel = f"{seg.group}/{seg.index:0{width}d}_{seg.group}_{seg.voltage:.4f}V.txt"
        path = out_dir / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        pd.DataFrame(arr).to_csv(path, sep="\t", index=False, header=False)
        items.append(dict(file=rel, index=seg.index, group=seg.group, voltage=seg.voltage,
                          sheet=str(seg.sheet), segment=seg.seg_num, points=int(len(arr))))
        rows.append([seg.index, seg.sheet, seg.seg_num, f"{seg.voltage:.4f}", seg.group, rel])

    pd.DataFrame(rows, columns=["序号", "工作表", "Segment编号", "电压(V)", "分组", "文件"]).to_csv(
        out_dir / "summary.csv", index=False, encoding="utf-8-sig")
    manifest = dict(source=source_name, zim_sign=decided,
                    freq_min=None if freq_min is None else float(freq_min), items=items)
    (out_dir / MANIFEST_NAME).write_text(json.dumps(manifest, ensure_ascii=False, indent=2),
                                         encoding="utf-8")

    by_group = {g: sum(1 for it in items if it["group"] == g) for g in GROUPS}
    log_fn(f"DRT 输入已写入：{out_dir}（共 {len(items)} 条谱：" +
           " / ".join(f"{g} {n}" for g, n in by_group.items()) + "）")
    return dict(out_dir=str(out_dir), count=len(items), by_group=by_group,
                skipped=len(skipped), zim_sign=decided)


def read_manifest(folder):
    """读取 DRT 输入文件夹里的清单；不是联动生成的文件夹时返回 None。"""
    p = Path(folder) / MANIFEST_NAME
    if not p.is_file():
        return None
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return None
