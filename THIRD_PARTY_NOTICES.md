# 第三方代码许可声明

ECSuite 自己的代码按 GPL-3.0 发布（全文见 [`LICENSE`](LICENSE)）。下面这些部分各按自己的许可证发布。

## pyDRTtools

`pyDRTtools/` 目录是 [pyDRTtools](https://github.com/ciuccislab/pyDRTtools) 的原样拷贝（MIT 许可，版本见 [`pyDRTtools/UPSTREAM.md`](pyDRTtools/UPSTREAM.md)），许可全文见 [`pyDRTtools/LICENSE`](pyDRTtools/LICENSE)。

## EISMaster

`ecsuite/core/eisfit/guess.py` 里自动找分界点时的平滑与寻峰谷方法改编自 [EISMaster](https://github.com/Jakiewbe/EISMaster) 的 `analysis/segmentation.py`；“EIS 拟合”页的功能设计也参考了 EISMaster。其许可如下：

```
MIT License

Copyright (c) 2026 Jakiec

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
```

## NewareNDA

新威 `.ndax / .nda` 文件用 [NewareNDA](https://github.com/d-cogswell/NewareNDA)（Python 包，打包进 exe）读取，其许可如下：

```
Copyright (c) 2022-2024 SES AI Corporation, All rights reserved.

Redistribution and use in source and binary forms, with or without modification, are permitted provided that the following conditions are met:

1. Redistributions of source code must retain the above copyright notice, this list of conditions and the following disclaimer.

2. Redistributions in binary form must reproduce the above copyright notice, this list of conditions and the following disclaimer in the documentation and/or other materials provided with the distribution.

3. Neither the name of the copyright holder nor the names of its contributors may be used to endorse or promote products derived from this software without specific prior written permission.

THIS SOFTWARE IS PROVIDED BY THE COPYRIGHT HOLDERS AND CONTRIBUTORS "AS IS" AND ANY EXPRESS OR IMPLIED WARRANTIES, INCLUDING, BUT NOT LIMITED TO, THE IMPLIED WARRANTIES OF MERCHANTABILITY AND FITNESS FOR A PARTICULAR PURPOSE ARE DISCLAIMED. IN NO EVENT SHALL THE COPYRIGHT HOLDER OR CONTRIBUTORS BE LIABLE FOR ANY DIRECT, INDIRECT, INCIDENTAL, SPECIAL, EXEMPLARY, OR CONSEQUENTIAL DAMAGES (INCLUDING, BUT NOT LIMITED TO, PROCUREMENT OF SUBSTITUTE GOODS OR SERVICES; LOSS OF USE, DATA, OR PROFITS; OR BUSINESS INTERRUPTION) HOWEVER CAUSED AND ON ANY THEORY OF LIABILITY, WHETHER IN CONTRACT, STRICT LIABILITY, OR TORT (INCLUDING NEGLIGENCE OR OTHERWISE) ARISING IN ANY WAY OUT OF THE USE OF THIS SOFTWARE, EVEN IF ADVISED OF THE POSSIBILITY OF SUCH DAMAGE.
```

## xmltodict

NewareNDA 依赖的 [xmltodict](https://github.com/martinblech/xmltodict)（打包进 exe），其许可如下：

```
Copyright (C) 2012 Martin Blech and individual contributors.

Permission is hereby granted, free of charge, to any person obtaining a copy of this software and associated documentation files (the "Software"), to deal in the Software without restriction, including without limitation the rights to use, copy, modify, merge, publish, distribute, sublicense, and/or sell copies of the Software, and to permit persons to whom the Software is furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY, FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM, OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE SOFTWARE.
```

## 蓝电 .cex 读取

`ecsuite/core/cycler/land_cex.py` 是 ECSuite 自己编写的蓝电 `.cex` 读取代码，不包含蓝电软件或其读取库的任何代码；开发时只用蓝电官方读取库的输出作为对照数据检验结果。

## 打包进 exe 的其他组件

源码仓库里不含这些组件，只有发布的 exe 里有。

| 组件 | 许可证 |
|---|---|
| Python | PSF License |
| PyQt5 | GPL v3 |
| Qt 5（PyQt5-Qt5） | LGPL v3 |
| PyQt5-sip | BSD-2-Clause |
| NumPy、SciPy、pandas、contourpy、cycler、kiwisolver、python-dateutil、click、threadpoolctl | BSD 类 |
| matplotlib | Matplotlib License（PSF 类） |
| openpyxl、et_xmlfile、fonttools、pyparsing | MIT |
| Pillow | MIT-CMU |
| packaging | Apache-2.0 或 BSD-2-Clause |
| tzdata | Apache-2.0 |
| MCP Python SDK（mcp、mcp_types） | MIT（只在 `ecsuite-cli.exe` 里，下面几行同） |
| anyio、pydantic、pydantic_core、jsonschema、jsonschema-specifications、referencing、rpds-py、attrs、annotated-types、typing-inspection、h11、PyJWT、truststore | MIT |
| httpx2、httpcore2、starlette、uvicorn、sse-starlette、idna、pycparser | BSD 类 |
| cffi | MIT-0 |
| typing_extensions、pywin32 | PSF License |
| cryptography | Apache-2.0 或 BSD-3-Clause |
| python-multipart、opentelemetry-api | Apache-2.0 |
| PyInstaller 启动程序 | GPL-2.0，带允许打包任意程序的例外 |
