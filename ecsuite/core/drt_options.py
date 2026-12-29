# -*- coding: utf-8 -*-
"""参数选项（轻量模块，不导入任何计算库，界面可以秒开）。"""
from dataclasses import dataclass


# ---- pyDRTtools 接受的选项 ----
# 上游从 2.x 起不再接受 Inverse Quadric 和 Cauchy：尾部衰减太慢，会把串联电阻吃掉（R∞ 变成 0）
DISCRETIZATIONS = ["Gaussian", "C2 Matern", "C4 Matern", "C6 Matern",
                   "Inverse Quadratic", "PWL"]
DATA_USED = ["Combined Re-Im Data", "Re Data", "Im Data"]
# 下标即 induct_used 的取值（与原版 GUI 下拉框顺序一致）
INDUCTANCE = ["Fitting w/o Inductance", "Fitting with Inductance", "Discard Inductive Data"]
DERIVATIVES = ["1st order", "2nd order"]
LAMBDA_METHODS = ["custom", "GCV", "mGCV", "rGCV", "LC", "kf", "re-im"]
RBF_SHAPES = ["FWHM Coefficient", "Shape Factor"]
# 基函数中心放在哪些 τ 上（只决定算得准不准，不改变 τ 轴的含义）
#   1/(2πf)：上游默认，再向慢端延 0.8 个数量级；最快的过程也能放在正确的位置
#   1/f    ：v1.10.0 及以前的做法，也是 MATLAB 版 DRTtools 的默认；和以前的结果比较时用
TAU_GRIDS = ["1/(2pi f)", "1/f"]
TAU_GRID_LABELS = {"1/(2pi f)": "1/(2πf)（默认）", "1/f": "1/f（旧版，v1.10.0 及以前）"}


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
    tau_grid: str = "1/(2pi f)"
