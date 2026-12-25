# -*- coding: utf-8 -*-
"""ECSuite：电化学数据处理工具箱（ECTools + DRT_Batch 合并版）。"""
import os
import sys

__version__ = "1.10.0"
APP_NAME = "ECSuite"
APP_TITLE = "ECSuite 电化学数据处理工具箱"


def resource_path(name: str) -> str:
    """资源文件路径：打包成 exe 后在 sys._MEIPASS/assets，源码运行时在项目的 assets 目录。"""
    base = getattr(sys, "_MEIPASS", os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    return os.path.join(base, "assets", name)
