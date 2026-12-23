# -*- coding: utf-8 -*-
"""允许通过 `python -m ecsuite` 调用命令行接口。"""

from .cli import main


if __name__ == "__main__":
    raise SystemExit(main())
