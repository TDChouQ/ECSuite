# -*- coding: utf-8 -*-
"""参数选项（轻量模块，不导入任何计算库，界面可以秒开）。"""
from dataclasses import dataclass


# ---- 与 pyDRTtools 原版 GUI 一致的选项 ----
DISCRETIZATIONS = ["Gaussian", "C2 Matern", "C4 Matern", "C6 Matern",
                   "Inverse Quadratic", "Inverse Quadric", "Cauchy", "PWL"]
DATA_USED = ["Combined Re-Im Data", "Re Data", "Im Data"]
# 下标即 induct_used 的取值（与原版 GUI 下拉框顺序一致）
INDUCTANCE = ["Fitting w/o Inductance", "Fitting with Inductance", "Discard Inductive Data"]
DERIVATIVES = ["1st order", "2nd order"]
LAMBDA_METHODS = ["custom", "GCV", "mGCV", "rGCV", "LC", "kf", "re-im"]
RBF_SHAPES = ["FWHM Coefficient", "Shape Factor"]


@dataclass
class DRTParams:
    discretization: str = "Gaussian"
    data_used: str = "Combined Re-Im Data"
    induct_idx: int = 1            # 与原 run_DRT.py 默认值一致（= Fitting with Inductance）
    derivative: str = "1st order"
    param_select: str = "custom"
    lambda_reg: float = 1e-3
    rbf_shape: str = "FWHM Coefficient"
    fwhm: float = 0.5
