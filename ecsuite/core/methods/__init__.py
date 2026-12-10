# -*- coding: utf-8 -*-
"""
电化学实验方法自动生成（辰华 CHI 宏脚本 / 东华 XML 方法文件）。
"""
from .protocol import (
    CHI_DEFAULT_CP_TIME_LIMIT,
    DONGHUA_DEFAULT_CP_TIME_LIMIT,
    CellType,
    CVParams,
    InsituParams,
    Step,
    build_cv_steps,
    build_insitu_steps,
    cp_split_count,
    estimate_max_cp_time,
    fmt_num,
    format_rate_mv,
    initial_eis_count,
    insitu_warnings,
    make_points,
    validate_cv,
    validate_insitu,
)
from . import chi_macro, donghua_xml

__all__ = [
    "CHI_DEFAULT_CP_TIME_LIMIT",
    "DONGHUA_DEFAULT_CP_TIME_LIMIT",
    "CellType",
    "CVParams",
    "InsituParams",
    "Step",
    "build_cv_steps",
    "build_insitu_steps",
    "cp_split_count",
    "estimate_max_cp_time",
    "fmt_num",
    "format_rate_mv",
    "initial_eis_count",
    "insitu_warnings",
    "make_points",
    "validate_cv",
    "validate_insitu",
    "chi_macro",
    "donghua_xml",
]
