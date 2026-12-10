# -*- mode: python ; coding: utf-8 -*-
# PyInstaller 打包配置（build_exe.bat 会调用它）。
#   默认：单文件 dist\ECSuite.exe
#   设置环境变量 ECSUITE_ONEDIR=1：文件夹版 dist\ECSuite\ECSuite.exe（启动更快）
import os
import re

from PyInstaller.utils.hooks import collect_all, collect_submodules
from PyInstaller.utils.win32.versioninfo import (FixedFileInfo, StringFileInfo, StringStruct, StringTable,
                                                 VarFileInfo, VarStruct, VSVersionInfo)

ONEDIR = os.environ.get("ECSUITE_ONEDIR") == "1"
ROOT = os.path.abspath(SPECPATH)
with open(os.path.join(ROOT, "ecsuite", "__init__.py"), encoding="utf-8") as fh:
    VERSION = re.search(r'__version__ = "([^"]+)"', fh.read()).group(1)
nums = tuple(int(x) for x in (VERSION.split(".") + ["0", "0", "0"])[:4])

datas = [
    ("assets", "assets"),
    ("ecsuite/core/origin_script.py", "ecsuite/core"),
    ("ecsuite/resources", "ecsuite/resources"),
]
binaries = []
hiddenimports = ["openpyxl"] + collect_submodules("pyDRTtools") + collect_submodules("ecsuite")
d, b, h = collect_all("cvxopt")
datas += d
binaries += b
hiddenimports += h

a = Analysis(
    ["main.py"],
    pathex=[ROOT],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    excludes=["tkinter", "PyQt6", "PySide2", "PySide6", "IPython", "jupyter"],
    noarchive=False,
)
pyz = PYZ(a.pure)

# 解压阶段显示的启动图（assets/splash.png 由 tools/make_splash.py 生成），下方一行显示解压进度
splash = Splash(
    "assets/splash.png",
    binaries=a.binaries,
    datas=a.datas,
    text_pos=(70, 255),
    text_size=9,
    # 字体名有空格时要用花括号括起来：PyInstaller 原样写进 Tcl 脚本，不加括号脚本会出错，只剩一个空白窗口
    text_font="{Microsoft YaHei UI}",
    text_color="#6B7280",
    text_default="正在启动…",
    minify_script=True,
    always_on_top=True,
)

version_info = VSVersionInfo(
    ffi=FixedFileInfo(filevers=nums, prodvers=nums),
    kids=[
        StringFileInfo([StringTable("080404B0", [
            StringStruct("CompanyName", "TDChouQ"),
            StringStruct("FileDescription", "ECSuite 电化学数据处理工具箱"),
            StringStruct("FileVersion", VERSION),
            StringStruct("InternalName", "ECSuite"),
            StringStruct("OriginalFilename", "ECSuite.exe"),
            StringStruct("ProductName", "ECSuite"),
            StringStruct("ProductVersion", VERSION),
            StringStruct("LegalCopyright", "DRT computation: pyDRTtools (MIT License)"),
        ])]),
        VarFileInfo([VarStruct("Translation", [0x0804, 1200])]),
    ],
)

common = dict(name="ECSuite", console=False, icon="assets/app.ico", version=version_info, upx=False)

if ONEDIR:
    exe = EXE(pyz, a.scripts, splash, [], exclude_binaries=True, **common)
    coll = COLLECT(exe, a.binaries, a.datas, splash.binaries, name="ECSuite", upx=False)
else:
    exe = EXE(pyz, a.scripts, a.binaries, a.datas, splash, splash.binaries, [], runtime_tmpdir=None, **common)
