# -*- coding: utf-8 -*-
"""
统一表格读取与数据格式识别（东华 Excel/TXT/CSV、辰华 CHI TXT）。

- read_sheets(path)   读取 .xlsx/.xls（全部工作表）或 .txt/.csv（单工作表 "Sheet1"），
                      返回 dict[str, pd.DataFrame]（header=None, dtype=object）
- detect_format(path) 识别文件格式："donghua" | "chi" | "unknown"
"""
import re
from pathlib import Path

import pandas as pd

EXCEL_EXTS = (".xlsx", ".xls")
TEXT_ENCODINGS = ("utf-8-sig", "gbk", "latin-1")

CHI_TECHNIQUES = {
    "A.C. Impedance",
    "Cyclic Voltammetry",
    "Chronopotentiometry",
    "Linear Sweep Voltammetry",
}

DONGHUA_SEGMENT_RE = re.compile(r"^Segment\d+\(")


def decode_text(path) -> str:
    """按 utf-8-sig → gbk → latin-1 顺序解码文本文件。"""
    raw = Path(path).read_bytes()
    for enc in TEXT_ENCODINGS:
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("latin-1")


def _split_line(line: str) -> list[str]:
    """按逗号切分一行；若不含逗号则回退到制表符或分号。"""
    if "," in line:
        return line.split(",")
    if "\t" in line:
        return line.split("\t")
    if ";" in line:
        return line.split(";")
    return [line]


def read_sheets(path) -> dict[str, pd.DataFrame]:
    """
    读取数据文件为 {工作表名: DataFrame}（无表头、dtype=object）。

    - .xlsx / .xls：读取全部工作表（与原 pd.ExcelFile 行为一致）。
    - .txt / .csv：返回单工作表 {"Sheet1": df}；空行转为全 None 行，列数不等时用 None 补齐。
    """
    p = Path(path)
    ext = p.suffix.lower()
    if ext in EXCEL_EXTS:
        sheets = pd.read_excel(p, sheet_name=None, header=None, dtype=object)
        return dict(sheets)

    text = decode_text(p)
    lines = text.splitlines()
    if not lines:
        return {"Sheet1": pd.DataFrame(dtype=object)}

    rows: list[list] = []
    max_cols = 0
    for line in lines:
        if line.strip() == "":
            rows.append([])
            continue
        parts = [c.strip() for c in _split_line(line)]
        cells = [c if c != "" else None for c in parts]
        if len(cells) > max_cols:
            max_cols = len(cells)
        rows.append(cells)

    if max_cols == 0:
        return {"Sheet1": pd.DataFrame([[None]] * len(rows), dtype=object)}

    padded = [
        (r + [None] * (max_cols - len(r))) if r else [None] * max_cols
        for r in rows
    ]
    return {"Sheet1": pd.DataFrame(padded, dtype=object)}


def _has_donghua_marker_in_df(df: pd.DataFrame) -> bool:
    """检查 DataFrame 任意单元格是否匹配 ^Segment\\d+\\(。"""
    if df is None or df.empty:
        return False
    for row in df.itertuples(index=False, name=None):
        for val in row:
            if isinstance(val, str) and DONGHUA_SEGMENT_RE.match(val.strip()):
                return True
    return False


def detect_format(path) -> str:
    """
    自动识别数据文件格式，返回 "donghua" | "chi" | "unknown"。

    - CHI：前 20 行内有以 "Instrument Model:" 开头且含 "CHI" 的行，
           或第 2 行为常见 CHI 方法名（A.C. Impedance / Cyclic Voltammetry 等）。
    - 东华：任意单元格匹配 ^Segment\\d+\\(（Excel 仅检查第一个工作表）。
    """
    p = Path(path)
    ext = p.suffix.lower()
    if ext in EXCEL_EXTS:
        df0 = pd.read_excel(p, sheet_name=0, header=None, dtype=object)
        return "donghua" if _has_donghua_marker_in_df(df0) else "unknown"

    text = decode_text(p)
    lines = text.splitlines()
    head = [ln.strip() for ln in lines[:20]]
    for ln in head:
        if ln.startswith("Instrument Model:") and "CHI" in ln:
            return "chi"
    if len(head) >= 2 and head[1] in CHI_TECHNIQUES:
        return "chi"

    for ln in lines:
        if not ln.strip():
            continue
        for cell in _split_line(ln):
            if DONGHUA_SEGMENT_RE.match(cell.strip()):
                return "donghua"
    return "unknown"
