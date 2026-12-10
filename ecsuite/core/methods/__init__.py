# -*- coding: utf-8 -*-
"""
电化学实验方法自动生成（辰华 CHI 宏脚本 / 东华 XML 方法文件）。
"""
from .protocol import (
    CellType,
    CVParams,
    InsituParams,
    Step,
    build_cv_steps,
    build_insitu_steps,
    estimate_max_cp_time,
    fmt_num,
    format_rate_mv,
    insitu_warnings,
    make_points,
    validate_cv,
    validate_insitu,
)
from . import chi_macro, donghua_xml

__all__ = [
    "CellType",
    "CVParams",
    "InsituParams",
    "Step",
    "build_cv_steps",
    "build_insitu_steps",
    "estimate_max_cp_time",
    "fmt_num",
    "format_rate_mv",
    "insitu_warnings",
    "make_points",
    "validate_cv",
    "validate_insitu",
    "chi_macro",
    "donghua_xml",
]
