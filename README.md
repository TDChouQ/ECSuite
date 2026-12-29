# ECSuite 电化学数据处理工具箱

把 **ECTools**（CV 分段、扩散系数、原位 EIS 分段）和 **DRT_Batch**（DRT 批量处理）合并成的一个桌面程序（PyQt5，Windows）。CV 和 EIS 分段的处理逻辑与原程序相同，DRT 从 v1.10.1 起使用新版 pyDRTtools，原位 EIS 分段的结果可以直接送去做 DRT 或等效电路拟合。另外可以直接读蓝电、新威充放电仪的原始数据，做循环、倍率、dQ/dV 和 GITT 分析。

- **使用教程**：[docs/tutorial.md](docs/tutorial.md)
- **命令行接口**（给 AI 助手和脚本调用，输出 JSON）：[docs/cli.md](docs/cli.md)
- **下载 exe**：[Releases](https://github.com/TDChouQ/ECSuite/releases)。exe 没有代码签名，Windows 弹出安全提示时点“更多信息 → 仍要运行”；想以后不再提示，右键 exe → 属性 → 勾选“解除锁定”（详见[教程](docs/tutorial.md#windows-弹出安全提示)）

> **使用 DRT 功能发表结果时必须引用文献。** 本程序的 DRT 计算代码来自开源软件 [pyDRTtools](https://github.com/ciuccislab/pyDRTtools)（F. Ciucci 课题组，MIT 许可），ECSuite 只是加了批处理和界面。要引用的文献见[引用](#引用)。

> **DRT 用哪个版本**：v1.10.1 起换用新版 pyDRTtools，DRT 结果和以前的版本不同。需要和以前算的 DRT 数据保持一致时，请继续用 [v1.10.0](https://github.com/TDChouQ/ECSuite/releases/tag/v1.10.0)；没有这个要求，建议用最新版。其他功能的计算没有变化。

## 功能

功能分两组，侧边栏顶部“电化学 | 电池”随时切换，组内再切换仪器：

**电化学工作站**（东华、辰华 CHI）

| 页面 | 作用 |
|---|---|
| 方法生成器 | 按电池类型（正极 / 负极 / 全电池）和参数生成原位 EIS / 多扫速 CV 方法文件（辰华 `.mcr` 宏、东华 `.xml`），支持检查预览与按容量自动拆段 |
| CV 分段导出 | 读取东华（`.xlsx/.xls/.txt/.csv`）或辰华（单/多扫速 `.txt` 合并）循环伏安数据，按 Segment 拆分导出、出图并汇总峰电流（`segment_extrema.xlsx`）；可手动选圈，画不同扫速 CV 的热图，算扣基线的峰电流、b 值和电容贡献（均含 Origin 脚本） |
| 扩散系数计算 | Randles–Ševčík 方程，对 i_p 与 √v 线性拟合，由阳极峰、阴极峰分别计算 D |
| 原位 EIS 分段 | 读取东华（`.xlsx/.xls/.txt/.csv`）或辰华 EIS 数据文件夹，按电位分为 initial / charge / discharge，导出 txt 和 `summary.csv`；充电、放电分几次测的数据可以按顺序合并成一套再处理 |
| DRT 分析 | 基于 pyDRTtools 的 Simple Run（Tikhonov 正则化），批量计算 DRT，输出数据、DRT 图、Nyquist 图，以及每个峰的位置和面积（电阻） |
| EIS 拟合 | 等效电路 CNLS 拟合：锂电常用模板（单弧 / 双弧 / 有限扩散 / 带电感等）、自动识别单双弧，或自定义 CDC；自动 / 手动分界点估初值；批量拟合整个原位序列并画参数趋势；导出参数汇总（xlsx / txt）、拟合曲线与图，可选 Origin 脚本；可以做 KK 检验，并把弧电阻和 DRT 峰面积对照 |
| 活化能 | 由不同温度下的电阻按 Arrhenius 公式求表观活化能，给出误差和置信区间；可接收 EIS 拟合的结果 |

**电池测试仪**（蓝电 LAND、新威 Neware）

| 页面 | 作用 |
|---|---|
| 方法生成器 | 按参数生成化成 + 循环、倍率、GITT 测试程序（负极半电池先放电，正极半电池 / 全电池先充电）：新威输出 BTS 工步文件 `.xml`（按质量 × 比容量 × 倍率算电流），蓝电输出 LANDProc 可导入的 `.json`（倍率工步；暂不支持 GITT）；充、放电默认同一倍率，也可以分开设；保存前逐步预览并估算测试时长 |
| 充放电分析 | 直接读蓝电 `.cex`、新威 `.ndax / .nda`（读出活性物质质量、标称比容量和设定倍率，均可手动改）；逐圈汇总（比容量、面积容量、库仑效率、能量效率、平均 / 中值电压、极化、保持率），库仑效率方向按第一个工步自动判断或手动指定；自动识别倍率测试并分段统计（含恢复率）；所选圈的充放电曲线和 dQ/dV；dQ/dV 峰位随圈数变化和热图；GITT 扩散系数；多文件对比；导出 Excel / txt / PNG，可选 Origin 脚本 |

其他：任何一张图都能点右键，按单栏 / 双栏尺寸复制，或存成 PDF / SVG / PNG / TIFF；导出时按实际设置自动写一段数据处理方法说明；各页的数据文件和设置可以存成工程文件（`.ecsproj`），下次接着做；浅色 / 深色主题；右下角托盘图标（任务完成时弹出通知，可选关闭窗口时最小化到托盘）；启动画面；有新版本时在软件里提示。更新记录见 [CHANGELOG.md](CHANGELOG.md)。

## 原位 EIS 分段 → DRT 联动

在“原位 EIS 分段”页选好 Excel 后有三种用法：

1. **开始拆分并导出 ZIP**：只拆分，与原 ECTools 相同。完成后提示条里有“把这次结果送入 DRT”。
2. **拆分并送入 DRT 页面**：照常导出分段 ZIP，同时在输出文件夹生成 `<Excel名>_DRT输入/`，自动跳到 DRT 页面并填好，确认参数后开始。可以只勾选 charge 或 discharge。
3. **一键拆分 + DRT**：用 DRT 页面当前的参数一次做完，得到 `<Excel名>_EIS分段+DRT.zip`：

```
<Excel名>_EIS分段+DRT/
├── 01_EIS分段/      与单独拆分得到的 ZIP 内容相同
├── 02_DRT输入/      送进 DRT 的三列数据（f, Z′, Z″），按 initial / charge / discharge 分文件夹
└── 03_DRT/
    ├── data_out/<分组>/xxx_DRT.txt      两列：tau (s)、gamma (Ω)
    ├── figures/<分组>/xxx_DRT.png、xxx_Nyquist.png
    ├── origin/DRT_Origin.py              （可选）Origin 脚本
    ├── summary/                          原位汇总
    │   ├── DRT_all.xlsx / DRT_all.txt   第一列 tau，其余每列一条谱（按测量顺序）
    │   ├── DRT_overlay_all.png、DRT_overlay_<分组>.png
    │   ├── DRT_map.png、DRT_map_log.png  横轴 tau，纵轴测量顺序（标电位），颜色为 gamma
    │   └── Nyquist_overlay_all.png
    └── parameters.txt
```

说明：

- 充电和放电分两次测（电位点太多、仪器一个方法装不下）时，打开“数据分几次测”，把几份数据按测量先后加进清单，上面三种用法都按合并后的整套数据处理。
- DRT 需要保留物理符号的 Z″（容抗弧为负）。“虚部符号”默认自动判断：绝大多数点为正时认为数据存的是 −Z″，导出时取反；也可以手动指定。
- 各段频率范围不同时，汇总表和汇总图会插值到统一的对数 tau 网格（`parameters.txt` 里有说明）；每个文件单独的 `xxx_DRT.txt` 不受影响。
- DRT 输入文件名形如 `003_discharge_1.8928V.txt`：测量序号、分组、名义电位。

## 用 Origin 打开结果

Origin 的项目文件（.opju）是私有格式，只能由 Origin 自己保存，所以程序输出的是一个 **Origin 脚本**。DRT 页“③ 导出压缩包”里打开 **同时输出 Origin 脚本**，压缩包里会多一个 `origin/` 文件夹（一键拆分 + DRT 也会带上）：

- `DRT_Origin.py`：自带本次全部 DRT 结果的脚本
- `如何在Origin里生成图表.txt`：用法

运行本程序的电脑不需要有 Origin。之后在任何装有 Origin 2021 及以上的电脑上（不需要另外安装任何东西）：

1. 打开 Origin，新建一个空项目
2. 菜单 Window → Script Window，输入 `run -pyf "脚本的完整路径"` 回车
3. 等几秒到十几秒，自己另存为 .opju

脚本只往当前项目里添加内容，不会新建、关闭或保存项目。得到：

- 工作簿 `DRT`：工作表 all / initial / charge / discharge，第一列 τ，其余每列一条谱的 γ，列的长名称是“序号 分组 电位”（如 `#3 discharge 1.8927V`）
- 工作簿 `Nyquist`：每条谱两列 Z′、−Z″
- 图的样式与 `summary/` 里的 PNG 一致（viridis 配色、右侧色标、方框坐标轴、对数横轴）：
  - `DRT_all`（按测量顺序着色）、`DRT_initial` / `DRT_charge` / `DRT_discharge`（按电位着色）
  - `DRT_map`、`DRT_map_log`：二维图，横轴 τ，纵轴测量顺序（刻度标电位，白色虚线分开各分组），颜色为 γ，线性 / 对数色标各一张
  - `Nyquist`：按测量顺序着色
- 工作簿 `DRT_map`、`DRT_map_log`、`DRT_aux` 是画二维图和色标用的辅助数据：二维图的数据在色标下限处截断，没有数据的格子填了一个低于下限的数（显示为灰色），分析请用工作簿 `DRT` 里的原始数值

所有图都是普通的 Origin 图，可以继续调整。与 PNG 的差别：Nyquist 图没有强制等比例坐标；每个文件单独的 DRT / Nyquist 图不放进 Origin（PNG 在 `figures/` 里）。

另外，CV 分段完成后可以点“用此结果计算扩散系数”，自动取出 `segment_extrema.xlsx` 并跳到扩散系数页。

## 运行

需要 Python 3.12 或更新版本（pyDRTtools 的要求）：

```
pip install -r requirements.txt
python main.py
```

也可以双击 `run.bat`（优先使用本文件夹里的 `.venv`）。

命令行接口（不开界面，结果以 JSON 输出，用法见 [docs/cli.md](docs/cli.md)）：

```
python -m ecsuite schema
python -m ecsuite inspect 数据文件
```

也可以作为 MCP 服务接到 Claude 等 AI 助手里（`ecsuite-cli.exe mcp`），见 [docs/mcp.md](docs/mcp.md)。


## 测试

```
pip install pytest
python -m pytest tests
```

把环境变量 `ECSUITE_SRC` 指向放有原版 `ECTools/` 和 `DRT_Batch/` 源码的文件夹时，会额外做 CV、EIS 分段与原版输出逐字节对照的测试；没有时这部分自动跳过。DRT 用 `tests/data/` 里 v1.10.0 的结果作参考（合成谱）。

推送到 GitHub 后会自动在 Windows 上跑一遍（`.github/workflows/tests.yml`），只用合成数据。

## 代码结构

| 路径 | 内容 |
|---|---|
| `main.py` | 程序入口（界面） |
| `ecsuite/cli.py`、`cli_main.py` | 命令行接口，只调用 `ecsuite/core/`，不导入界面 |
| `ecsuite/mcp_server.py` | MCP 服务，工具由命令行的参数自动生成 |
| `packaging/` | Cage 插件和让它与软件保持一致的脚本 |
| `ecsuite/core/` | 计算核心，不依赖界面：`readers.py`、`chi_io.py`、`cv.py`、`diffusion.py`、`eis_split.py`、`drt_core.py`、`drt_options.py`、`drt_files.py`、`pipeline.py`、`origin_export.py`、`eis_check.py`（KK 检验）、`drt_peaks.py`（DRT 峰）、`eis_crosscheck.py`（和拟合对照）、`arrhenius.py`（活化能）、`methods/`（方法生成）、`eisfit/`（等效电路拟合）、`cycler/`（蓝电 / 新威读取与充放电分析） |
| `ecsuite/resources/` | 东华最小 XML 方法模板 |
| `ecsuite/ui/` | 界面：`main_window.py`、`theme.py`（浅色 / 深色）、`widgets.py`、`workers.py`、`pages/` |
| `pyDRTtools/` | pyDRTtools 计算包（ciuccislab，MIT 许可，未改动；版本见 `pyDRTtools/UPSTREAM.md`） |
| `assets/` | 图标 |

## DRT 参数说明

默认参数：Gaussian 离散、Combined Re-Im Data、1st order 导数、λ = 1e-3（custom）、FWHM 系数 0.5。电感处理的默认值是 1（Fitting with Inductance），取值含义与 pyDRTtools 原版界面一致：0 = Fitting w/o Inductance，1 = Fitting with Inductance，2 = Discard Inductive Data。

τ 网格默认是 `1/(2πf)`（上游默认，能覆盖到最高频对应的过程）；`1/f` 是 v1.10.0 及以前的旧网格，只在和旧结果比较时用。

## 引用

DRT 计算直接使用 [pyDRTtools](https://github.com/ciuccislab/pyDRTtools) 的代码，`pyDRTtools/` 目录是其原样拷贝（MIT 许可，版权声明见 [`pyDRTtools/LICENSE`](pyDRTtools/LICENSE)）。**使用 DRT 结果发表论文、报告或学位论文时，请按 pyDRTtools 的要求引用：**

1. 只要用了 DRT，都要引用下面两篇，并写明 pyDRTtools 的版本（本程序内置 2.5.6 开发版，提交 94c996c）：

   Wan, T. H., Saccoccio, M., Chen, C., & Ciucci, F. (2015). Influence of the discretization methods on the distribution of relaxation times deconvolution: implementing radial basis functions with DRTtools. *Electrochimica Acta*, 184, 483–499. https://doi.org/10.1016/j.electacta.2015.09.097

   Saccoccio, M., Wan, T. H., Chen, C., & Ciucci, F. (2014). Optimal regularization in distribution of relaxation times applied to electrochemical impedance spectroscopy: Ridge and Lasso regression methods – A theoretical and experimental study. *Electrochimica Acta*, 147, 470–482. https://doi.org/10.1016/j.electacta.2014.09.058

2. “λ 选择方法”用了 `custom` 以外的选项（GCV、mGCV、rGCV、LC、kf、re-im）时，另外引用：

   Maradesa, A., Py, B., Wan, T. H., Effat, M. B., & Ciucci, F. (2023). Selecting the regularization parameter in the distribution of relaxation times. *Journal of the Electrochemical Society*, 170, 030502. https://doi.org/10.1149/1945-7111/acbca4

完整的引用要求以 [pyDRTtools 的说明](https://github.com/ciuccislab/pyDRTtools#how-to-cite)为准。

EIS 拟合的功能设计参考了 [EISMaster](https://github.com/Jakiewbe/EISMaster)（MIT 许可），自动找分界点的平滑与寻峰谷方法改编自它的代码，许可声明见 [`THIRD_PARTY_NOTICES.md`](THIRD_PARTY_NOTICES.md)。CPE 有效电容按 Hsu–Mansfeld（*Corrosion* 2001, 57(9), 747–748）的公式换算。

## 许可证

ECSuite 按 [GPL-3.0](LICENSE) 发布：可以自由使用、修改和分发，分发修改过的版本时要按同一许可证提供源代码；不提供任何担保。`pyDRTtools/` 和其他第三方部分各按自己的许可证，见 [`THIRD_PARTY_NOTICES.md`](THIRD_PARTY_NOTICES.md)。
