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
from pandas import read_excel, DataFrame, to_numeric, notna

SEGMENT_PATTERN = re.compile(r"^Segment(\d+)\(循环伏安法\(Multiple CV\)\)$")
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


def parse_one_excel(xlsx_path: Path, work_dir: Path, make_figures: bool = True, progress=None):
    """
    解析单个 Excel，输出到 work_dir 目录：
      - work_dir/datas/SegmentX.txt
      - （可选）work_dir/figures/SegmentX.png
      - work_dir/segment_extrema.xlsx （每个 Segment 的电流最大正值 / 最小负值）
    返回：work_dir 的 Path（方便外部打包）
    """
    datas_dir = work_dir / "datas"
    datas_dir.mkdir(parents=True, exist_ok=True)

    fig_dir = work_dir / "figures"
    if make_figures:
        fig_dir.mkdir(parents=True, exist_ok=True)

    # 读取第一个工作表，全部按字符串读入
    df = read_excel(xlsx_path, sheet_name=0, header=None, dtype=str, engine="openpyxl")

    # 找到所有 Segment 标题所在的行
    segment_indices, segment_names = [], []
    for idx, val in df[0].items():
        if isinstance(val, str):
            m = SEGMENT_PATTERN.match(val.strip())
            if m:
                segment_indices.append(idx)
                segment_names.append(val.strip())

    if not segment_indices:
        raise ValueError(f"未在文件 {xlsx_path.name} 中找到任何 Segment 标题（SegmentX(循环伏安法(Multiple CV))）。")

    extrema_records = []
    total = len(segment_indices)

    # 逐个 Segment 切分
    for i, start_idx in enumerate(segment_indices):
        end_idx = segment_indices[i + 1] - 1 if i + 1 < len(segment_indices) else len(df) - 1
        seg_block = df.iloc[start_idx:end_idx + 1].reset_index(drop=True)

        # 在前几行中寻找 "E(V)" / "I(A)" 表头
        header_row_idx = None
        for j in range(1, min(5, len(seg_block))):
            vals = [str(x).strip() if notna(x) else "" for x in seg_block.iloc[j, :2].tolist()]
            if "E(V)" in vals[0] and "I(A)" in vals[1]:
                header_row_idx = j
                break
        if header_row_idx is None:
            header_row_idx = 1

        # 取表头之后的两列数据并清洗
        data = seg_block.iloc[header_row_idx + 1:, :2].copy()
        data = data.dropna(how="all")
        data = data[~(
            (data.iloc[:, 0].astype(str).str.strip() == "") &
            (data.iloc[:, 1].astype(str).str.strip() == "")
        )]
        data.columns = ["E(V)", "I(A)"]
        for c in ("E(V)", "I(A)"):
            data[c] = to_numeric(data[c], errors="coerce")
        data = data.dropna()

        seg_num = SEGMENT_PATTERN.match(segment_names[i]).group(1)

        # 导出 txt
        data.to_csv(datas_dir / f"Segment{seg_num}.txt", sep="\t", index=False)

        # 电流极值：最大正值 / 最小负值
        i_series = data["I(A)"]
        pos = i_series[i_series > 0]
        max_pos = pos.max() if not pos.empty else float("nan")
        neg = i_series[i_series < 0]
        min_neg = neg.min() if not neg.empty else float("nan")
        extrema_records.append({
            "Segment": int(seg_num),
            "Max_Pos_I(A)": max_pos,
            "Min_Neg_I(A)": min_neg,
        })

        if make_figures:
            _save_cv_figure(data, seg_num, fig_dir / f"Segment{seg_num}.png")
        if progress:
            progress(i + 1, total)

    # 汇总极值表
    if extrema_records:
        extrema_df = DataFrame(extrema_records).sort_values("Segment")
        extrema_df.to_excel(work_dir / EXTREMA_NAME, index=False)

    return work_dir


def export_cv_zip(xlsx_path, out_dir, make_figures=True, log=print, progress=None):
    """处理一个 Excel 并打包为 out_dir/<Excel名>.zip，返回 dict(zip_path, segments)。"""
    xlsx = Path(xlsx_path)
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    with tempfile.TemporaryDirectory(prefix="cv_split_") as tmp_root:
        tmp_root = Path(tmp_root)
        log(f"处理文件：{xlsx.name}")
        sub_folder = parse_one_excel(xlsx, tmp_root, make_figures=make_figures, progress=progress)
        n_seg = len(list((sub_folder / "datas").glob("Segment*.txt")))

        zip_path = out_dir / f"{xlsx.stem}.zip"
        log(f"正在打包：{zip_path.name}")
        with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            for item in sub_folder.rglob("*"):
                if item.is_file():
                    zf.write(item, arcname=str(item.relative_to(sub_folder)))
    log(f"完成：{zip_path}（共 {n_seg} 个 Segment）")
    return dict(zip_path=str(zip_path), segments=n_seg)


def extract_extrema(zip_path, dest_dir=None):
    """从 CV 结果 ZIP 里取出 segment_extrema.xlsx，放到 ZIP 旁边，返回路径（用于联动扩散系数计算）。"""
    zip_path = Path(zip_path)
    dest_dir = Path(dest_dir) if dest_dir else zip_path.parent
    target = dest_dir / f"{zip_path.stem}_{EXTREMA_NAME}"
    with zipfile.ZipFile(zip_path) as zf:
        target.write_bytes(zf.read(EXTREMA_NAME))
    return str(target)
