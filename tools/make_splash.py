# -*- coding: utf-8 -*-
"""生成 assets/splash.png（单文件 exe 解压阶段显示的启动图）。改了 ecsuite/ui/splash.py 的画面后重新运行。"""
import os
import sys

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from PyQt5 import QtWidgets  # noqa: E402

app = QtWidgets.QApplication(sys.argv[:1])
from ecsuite.ui import splash  # noqa: E402

img = splash.render_static(1.0)
out = os.path.join(ROOT, "assets", "splash.png")
img.save(out)
# Windows 上纯洋红 #FF00FF 会被当成透明色，检查一下没有用到
from PyQt5.QtGui import QColor  # noqa: E402
bad = any(img.pixelColor(x, y) == QColor("#FF00FF") for x in range(0, img.width(), 2) for y in range(0, img.height(), 2))
print(out, img.width(), "x", img.height(), "magenta:", bad)
