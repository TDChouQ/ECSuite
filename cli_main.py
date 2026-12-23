# -*- coding: utf-8 -*-
"""ECSuite 命令行可执行文件（ecsuite-cli.exe）入口。"""
import multiprocessing

from ecsuite.cli import main


if __name__ == "__main__":
    multiprocessing.freeze_support()
    raise SystemExit(main())
