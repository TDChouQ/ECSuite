# -*- coding: utf-8 -*-
"""
CV 分段导出（原 ECTools 的 parse_one_excel 与打包流程，数据处理逻辑不变，不依赖界面）。

输出 ZIP（与源 Excel 同名）：
    datas/SegmentX.txt
    figures/SegmentX.png        （可选）
    segment_extrema.xlsx        每个 Segment 的最大正电流 / 最小负电流
"""
import re
import tempfile
import zipfile
from pathlib import Path

import matplotlib
from matplotlib.figure import Figure
from matplotlib.backends.backend_agg import FigureCanvasAgg
from pandas import DataFrame, to_numeric, notna

from .readers import detect_format, read_sheets

SEGMENT_PATTERN = re.compile(r"^Segment(\d+)\(")
EXTREMA_NAME = "segment_extrema.xlsx"


def _save_cv_figure(data, seg_num, fig_path):
    """与原版 pyplot 出图的外观一致，但不使用 pyplot 全局状态（可在后台线程里画）。"""
    with matplotlib.rc_context({"axes.unicode_minus": False}):
        fig = Figure(tight_layout=True)
        FigureCanvasAgg(fig)
        ax = fig.add_subplot(111)
        ax.plot(data["E(V)"], data["I(A)"])
        ax.set_xlabel("E (V)")
        ax.set_ylabel("I (A)")
        ax.set_title(f"Segment {seg_num}")
        ax.grid(True)
        fig.savefig(fig_path, dpi=150, bbox_inches="tight")


def _is_e_header(cell: str) -> bool:
    c = cell.strip().lower()
    if not c or any(k in c for k in ("freq", "zre", "zim", "z'", 'z"')):
        return False
    return (
        any(k in c for k in ("e(v)", "e/v", "e / v", "potential", "电位", "电压"))
        or c in ("e", "v")
        or c.startswith(("e(", "e/"))
    )


def _is_i_header(cell: str) -> bool:
    c = cell.strip().lower()
    if not c or any(k in c for k in ("freq", "zre", "zim", "z'", 'z"')):
        return False
    return (
        any(k in c for k in ("i(a)", "i/a", "i / a", "i(ma)", "current", "电流"))
        or c == "i"
        or c.startswith(("i(", "i/"))
    )


def _find_ei_header_row(seg_block: DataFrame):
    """在 Segment 块前若干行内查找 E/I 表头行，返回 (row_idx, e_col, i_col) 或 None。"""
    limit = min(10, len(seg_block))
    for j in range(1, limit):
        row = [str(x).strip() if notna(x) else "" for x in seg_block.iloc[j].tolist()]
        e_idx = next((idx for idx, val in enumerate(row) if _is_e_header(val)), None)
        i_idx = next((idx for idx, val in enumerate(row) if idx != e_idx and _is_i_header(val)), None)
        if e_idx is not None and i_idx is not None:
            return j, e_idx, i_idx
    return None


def read_donghua_cv_segments(file_path: Path, log_fn=print) -> list[tuple[int, DataFrame]]:
    """
    读取东华 CV 文件（.xlsx/.xls/.txt/.csv），严格按 SegmentN(...) 标记分段，
    要求每段包含 E/I 表头列；个别坏段跳过并记录日志，若全文件均无 E/I 列则报错。
    不丢弃、不合并短段。
    """
    file_path = Path(file_path)
    sheets = read_sheets(file_path)
    if not sheets:
        raise ValueError(f"未在文件 {file_path.name} 中找到任何工作表或 Segment 标题。")
    df = next(iter(sheets.values()))
    if df is None or df.empty:
        raise ValueError(f"未在文件 {file_path.name} 中找到任何 Segment 标题（SegmentX(...)）。")

    # 找到所有 Segment 标题所在的行
    segment_indices, segment_nums = [], []
    for idx, val in df[0].items():
        if isinstance(val, str):
            m = SEGMENT_PATTERN.match(val.strip())
            if m:
                segment_indices.append(idx)
                segment_nums.append(int(m.group(1)))

    if not segment_indices:
        raise ValueError(f"未在文件 {file_path.name} 中找到任何 Segment 标题（SegmentX(...)）。")

    segments = []
    for i, start_idx in enumerate(segment_indices):
        end_idx = segment_indices[i + 1] - 1 if i + 1 < len(segment_indices) else len(df) - 1
        seg_block = df.iloc[start_idx:end_idx + 1].reset_index(drop=True)
        seg_num = segment_nums[i]

        # 必须找到 E/I 表头行（避免把原位 EIS 等非 CV 文件静默当成 CV）
        found = _find_ei_header_row(seg_block)
        if found is None:
            log_fn(f"跳过 Segment{seg_num}：未找到 E(V)/I(A) 表头行")
            continue
        header_row_idx, e_col, i_col = found

        # 取表头之后的 E/I 两列数据并清洗
        data = seg_block.iloc[header_row_idx + 1:, [e_col, i_col]].copy()
        data = data.dropna(how="all")
        data = data[~(
            (data.iloc[:, 0].astype(str).str.strip() == "") &
            (data.iloc[:, 1].astype(str).str.strip() == "")
        )]
        data.columns = ["E(V)", "I(A)"]
        for c in ("E(V)", "I(A)"):
            data[c] = to_numeric(data[c], errors="coerce")
        data = data.dropna()
        segments.append((seg_num, data))

    if not segments:
        raise ValueError("未找到 E/I 两列，这可能不是 CV 数据（例如原位 EIS 文件）")

    return segments


def _normalize_cv_df(df: DataFrame) -> DataFrame:
    """将 DataFrame 的两列统一成 ["E(V)", "I(A)"] 浮点列。"""
    if list(df.columns) == ["E(V)", "I(A)"]:
        return df
    out = df.copy()
    if "E" in out.columns and "I" in out.columns:
        out = out[["E", "I"]].copy()
        out.columns = ["E(V)", "I(A)"]
    else:
        out = out.iloc[:, :2].copy()
        out.columns = ["E(V)", "I(A)"]
    for c in ("E(V)", "I(A)"):
        out[c] = to_numeric(out[c], errors="coerce")
    return out.dropna()


def write_cv_segments(segments, work_dir: Path, make_figures: bool = True, progress=None,
                      scan_rates=None) -> Path:
    """
    将 [(seg_num, DataFrame)] 写成标准 CV 输出目录：
      - work_dir/datas/SegmentX.txt
      - （可选）work_dir/figures/SegmentX.png
      - work_dir/segment_extrema.xlsx（可选附加 Scan_Rate(V/s) 列）
    东华和 CHI 格式共用此写出函数。
    """
    work_dir = Path(work_dir)
    datas_dir = work_dir / "datas"
    datas_dir.mkdir(parents=True, exist_ok=True)

    fig_dir = work_dir / "figures"
    if make_figures:
        fig_dir.mkdir(parents=True, exist_ok=True)

    segments = list(segments)
    total = len(segments)
    extrema_records = []

    for i, (seg_num, raw_df) in enumerate(segments):
        data = _normalize_cv_df(raw_df)

        # 导出 txt
        data.to_csv(datas_dir / f"Segment{seg_num}.txt", sep="\t", index=False)

        # 电流极值：最大正值 / 最小负值
        i_series = data["I(A)"]
        pos = i_series[i_series > 0]
        max_pos = pos.max() if not pos.empty else float("nan")
        neg = i_series[i_series < 0]
        min_neg = neg.min() if not neg.empty else float("nan")
        rec = {
            "Segment": int(seg_num),
            "Max_Pos_I(A)": max_pos,
            "Min_Neg_I(A)": min_neg,
        }
        if scan_rates is not None:
            rec["Scan_Rate(V/s)"] = scan_rates.get(int(seg_num), float("nan"))
        extrema_records.append(rec)

        if make_figures:
            _save_cv_figure(data, seg_num, fig_dir / f"Segment{seg_num}.png")
        if progress:
            progress(i + 1, total)

    # 汇总极值表
    if extrema_records:
        extrema_df = DataFrame(extrema_records).sort_values("Segment")
        extrema_df.to_excel(work_dir / EXTREMA_NAME, index=False)

    return work_dir


def parse_one_excel(xlsx_path: Path, work_dir: Path, make_figures: bool = True, progress=None, log_fn=print):
    """
    解析单个 CV 文件（东华 .xlsx/.xls/.txt/.csv 或 CHI .txt），输出到 work_dir 目录：
      - work_dir/datas/SegmentX.txt
      - （可选）work_dir/figures/SegmentX.png
      - work_dir/segment_extrema.xlsx （每个 Segment 的电流最大正值 / 最小负值）
    返回：work_dir 的 Path（方便外部打包）
    """
    file_path = Path(xlsx_path)
    fmt = detect_format(file_path)
    if fmt == "chi":
        from .chi_io import chi_cv_to_segments
        _, segments = chi_cv_to_segments(file_path, log_fn=log_fn)
    else:
        segments = read_donghua_cv_segments(file_path, log_fn=log_fn)
    return write_cv_segments(segments, work_dir, make_figures=make_figures, progress=progress)


def export_cv_zip(xlsx_path, out_dir, make_figures=True, log=print, progress=None):
    """处理单个 CV 文件（东华或 CHI）并打包为 out_dir/<文件名>.zip，返回 dict(zip_path, segments, scan_rate)。"""
    xlsx = Path(xlsx_path)
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    scan_rate = None

    with tempfile.TemporaryDirectory(prefix="cv_split_") as tmp_root:
        tmp_root = Path(tmp_root)
        log(f"处理文件：{xlsx.name}")
        fmt = detect_format(xlsx)
        if fmt == "chi":
            from .chi_io import chi_cv_to_segments
            header, segments = chi_cv_to_segments(xlsx, log_fn=log)
            scan_rate = header.get("scan_rate")
            if scan_rate is not None:
                log(f"检测到扫速：{scan_rate:g} V/s")
            sub_folder = write_cv_segments(segments, tmp_root, make_figures=make_figures, progress=progress)
        else:
            sub_folder = parse_one_excel(xlsx, tmp_root, make_figures=make_figures, progress=progress, log_fn=log)
        n_seg = len(list((sub_folder / "datas").glob("Segment*.txt")))

        zip_path = out_dir / f"{xlsx.stem}.zip"
        log(f"正在打包：{zip_path.name}")
        with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            for item in sub_folder.rglob("*"):
                if item.is_file():
                    zf.write(item, arcname=str(item.relative_to(sub_folder)))
    log(f"完成：{zip_path}（共 {n_seg} 个 Segment）")
    return dict(zip_path=str(zip_path), segments=n_seg, scan_rate=scan_rate)


def load_chi_files_by_rate(paths, log=print):
    """读取多个辰华 CV 文件，按扫速升序排好，返回 [(路径, 扫速或 None, [(圈号, DataFrame)])]。
    缺少扫速的排在末尾，同扫速按文件名自然排序。合并导出和选圈共用，保证 Segment 编号一致。"""
    from .chi_io import _natural_key, chi_cv_to_segments

    loaded = []
    for p in map(Path, paths):
        header, segs = chi_cv_to_segments(p, log_fn=log)
        loaded.append((p, header.get("scan_rate"), segs))
    loaded.sort(key=lambda x: (x[1] is None, x[1] if x[1] is not None else float("inf"), _natural_key(x[0].name)))
    return loaded


def export_chi_cv_multi_zip(paths, out_dir, make_figures=True, log=print, progress=None):
    """
    合并多个不同扫速的 CHI CV 文件到一个标准 ZIP（datas/Segment1..N.txt、figures/、segment_extrema.xlsx）。
    - 单文件时直接委托给 export_cv_zip，行为完全一致；
    - 多文件时按扫速升序排列，Segment 编号连续递增，记录每个文件对应的 Segment 编号与扫速，
      并生成可直接填入扩散系数页的 diffusion_v 与 diffusion_seg（每个扫速默认取其最后一圈）。
    """
    file_paths = [Path(p) for p in paths]
    if not file_paths:
        raise ValueError("未提供任何 CHI CV 文件。")
    if len(file_paths) == 1:
        return export_cv_zip(file_paths[0], out_dir, make_figures=make_figures, log=log, progress=progress)

    from .methods.protocol import fmt_num

    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    loaded = load_chi_files_by_rate(file_paths, log)

    merged_segments = []
    seg_rate_map = {}
    file_groups = []
    cur_seg = 1
    for p, rate, segs in loaded:
        seg_nums = []
        for _, df in segs:
            merged_segments.append((cur_seg, df))
            if rate is not None:
                seg_rate_map[cur_seg] = float(rate)
            seg_nums.append(cur_seg)
            cur_seg += 1
        rate_txt = f"{fmt_num(rate)} V/s" if rate is not None else "未知扫速"
        span = f"Segment {seg_nums[0]}" if len(seg_nums) == 1 else f"Segment {seg_nums[0]}–{seg_nums[-1]}"
        log(f"文件 {p.name}（{rate_txt}）→ {span}")
        file_groups.append((p.name, rate, seg_nums))

    v_items = []
    seg_items = []
    for _, rate, seg_nums in file_groups:
        if rate is not None and seg_nums:
            v_items.append(fmt_num(rate))
            seg_items.append(str(seg_nums[-1]))

    with tempfile.TemporaryDirectory(prefix="cv_split_") as tmp_root:
        tmp_root = Path(tmp_root)
        sub_folder = write_cv_segments(
            merged_segments, tmp_root, make_figures=make_figures, progress=progress, scan_rates=seg_rate_map
        )
        n_seg = len(merged_segments)
        base_name = file_paths[0].parent.name or "CHI_CV"
        zip_path = out_dir / f"{base_name}_CV_merged.zip"
        log(f"正在打包：{zip_path.name}")
        with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            for item in sub_folder.rglob("*"):
                if item.is_file():
                    zf.write(item, arcname=str(item.relative_to(sub_folder)))

    log(f"完成：{zip_path}（合并 {len(file_paths)} 个文件，共 {n_seg} 个 Segment）")
    return dict(
        zip_path=str(zip_path),
        segments=n_seg,
        scan_rate=None,
        file_groups=file_groups,
        diffusion_v=" ".join(v_items),
        diffusion_seg=" ".join(seg_items),
    )


def extract_extrema(zip_path, dest_dir=None):
    """从 CV 结果 ZIP 里取出 segment_extrema.xlsx，放到 ZIP 旁边，返回路径（用于联动扩散系数计算）。"""
    zip_path = Path(zip_path)
    dest_dir = Path(dest_dir) if dest_dir else zip_path.parent
    target = dest_dir / f"{zip_path.stem}_{EXTREMA_NAME}"
    with zipfile.ZipFile(zip_path) as zf:
        target.write_bytes(zf.read(EXTREMA_NAME))
    return str(target)
