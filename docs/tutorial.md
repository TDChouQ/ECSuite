# ECSuite 使用教程

ECSuite 是一个处理**东华电化学工作站**导出数据的桌面程序，有四个功能：CV 分段导出、扩散系数计算、原位 EIS 分段、DRT 分析。左侧导航切换页面，左下角切换浅色 / 深色主题。

> **使用 DRT 功能发表结果时必须引用文献。** 本程序的 DRT 计算代码来自 Ciucci 课题组的开源软件 [pyDRTtools](https://github.com/ciuccislab/pyDRTtools)（MIT 许可），ECSuite 只是在外面加了批处理和界面。要引用的文献见本文最后的[引用](#引用)一节。

教程里的截图用的是合成的示例数据，不是真实测量结果。

## 目录

- [安装和启动](#安装和启动)
- [原位 EIS 分段](#原位-eis-分段)
- [DRT 分析](#drt-分析)
- [原位 EIS → DRT 联动](#原位-eis--drt-联动)
- [用 Origin 打开 DRT 结果](#用-origin-打开-drt-结果)
- [托盘图标](#托盘图标)
- [CV 分段导出](#cv-分段导出)
- [扩散系数计算](#扩散系数计算)
- [常见问题](#常见问题)
- [引用](#引用)

## 安装和启动

**用 exe（推荐）**：到 [Releases](https://github.com/TDChouQ/ECSuite/releases) 下载 `ECSuite.exe`，双击运行，不需要安装 Python。

- 单文件版每次启动要先解压，这时会显示启动画面，下面一行显示解压进度；之后加载圈转起来，主窗口随后出现。第一次启动较慢，之后一般几秒。
- exe 没有代码签名，第一次运行时 Windows 可能弹出提示，处理方法见下面的[Windows 弹出安全提示](#windows-弹出安全提示)。
- 打开后 DRT 页的按钮先显示“正在加载计算模块…”，几秒到十几秒后变成“开始处理”，其他页面不受影响。

**用源码**（Python 3.11 或 3.12）：

```
pip install -r requirements.txt
python main.py
```

### Windows 弹出安全提示

ECSuite.exe 没有代码签名（签名证书要付费，个人开发者也很难申请），所以从网上下载后，Windows 可能拦一下：

- **浏览器下载时**（Edge 提示“通常不会下载 ECSuite.exe”）：点右边的 **…** → **保留** → **仍然保留**。
- **双击运行时**（蓝色窗口“Windows 已保护你的电脑”）：点 **更多信息** → **仍要运行**。

不想每次都点，可以解除锁定，之后双击就不再提示：

1. 右键 `ECSuite.exe` → **属性**。
2. 在 **常规** 选项卡最下面“安全：此文件来自其他计算机……”一行，勾选 **解除锁定**，点 **确定**。

   没有这一行，说明文件没有被标记，不用处理。

也可以在 exe 所在文件夹打开 PowerShell，运行：

```
Unblock-File .\ECSuite.exe
```

- 只对从[本仓库 Releases](https://github.com/TDChouQ/ECSuite/releases) 下载的文件这样做，来路不明的 exe 不要解除锁定。
- 给同学拷贝时，先在自己电脑上解除锁定再拷，否则这个标记可能会跟着文件一起拷过去。

### 使用提示

所有路径输入框都支持把文件或文件夹直接拖进去。窗口大小、主题和上次用的参数会自动记住。

## 原位 EIS 分段

把东华工作站导出的原位 EIS Excel 按 Segment 拆成一条条谱，并按电位变化分成 initial / charge / discharge 三组。

![原位 EIS 分段页](images/eis.png)

### 输入文件的样子

一个工作表里连续放着很多段，每段以一行 `SegmentN(...)` 开头，下面是表头和数据：

| Segment1(控制电位EIS) | | | |
|---|---|---|---|
| Freq(Hz) | Zre(Ω) | Zim(Ω) | E(V) |
| 100000 | 1.9426 | -1.45923 | 2.30049 |
| 79432.8 | 2.17219 | -1.66578 | 2.30049 |
| … | | | |

必须有电位列（E），程序用每段电位的中位数作为这一段的名义电位，并据此命名和分组。

### 步骤

1. **输入 Excel 文件**：选择或拖入 `.xlsx` / `.xls`。输出文件夹会自动填成 Excel 所在的文件夹，可以改。
2. **导出选项**：
   - **初始段数**：前 N 段归入 `initial`。其余各段按电位的升降自动分成 `charge` 和 `discharge`。
   - **仅导出三列**：打开后每个 txt 只有 Freq / Zre / Zim 三列、没有表头；关闭则导出全部列并带表头。
   - **额外导出：Freq ≥ 阈值**：另存一份去掉低频点的三列文件（文件夹名带 `_freq_ge_0p1`）。
   - **额外导出：去掉 Freq，第三列乘 −1**：另存一份 Zre、−Zim 两列的文件（文件夹名带 `_noFreq_negZim`），方便直接画 Nyquist 图。
   - 两项额外导出只在“仅导出三列”打开时生效。
3. 点 **开始拆分并导出 ZIP**。

### 输出

`<Excel名>_eis_txt.zip`：

```
initial/2.3005.txt          文件名是名义电位；同组同电位的第二个文件叫 2.3005_1.txt
charge/…
discharge/…
summary.csv                 序号、工作表、Segment 编号、电压、分组
```

> 分组是按电位趋势自动判断的，拿到结果后请对照 `summary.csv` 看一眼是否符合你的实验。如果静置 / OCV 段不止两段，改“初始段数”。

## DRT 分析

对一批 EIS 谱做弛豫时间分布（DRT）计算，方法是 pyDRTtools 的 Simple Run（Tikhonov 正则化）。

![DRT 分析页](images/drt_linked.png)

### 输入数据

一个文件夹，里面每个文件是一条谱：**三列、没有表头**，频率 f / Hz、实部 Z′ / Ω、虚部 Z″ / Ω。`.txt` 用 Tab 或空格分隔，`.csv` 用逗号分隔。

**虚部要保留原始符号**：容抗部分是负数，不要改成 −Z″。页面上的“数据格式示例”可以查看并保存一份示例文件。

如果数据是原位 EIS，不用自己整理，见下一节的联动。

### 步骤

1. **① 数据文件夹**：选择或拖入。右边会显示找到了几个数据文件。数据分在子文件夹里时打开“包含子文件夹”。
2. **② 参数**：不确定就用默认值。

   | 参数 | 默认 | 说明 |
   |---|---|---|
   | 离散方法 | Gaussian | 径向基函数的类型 |
   | 使用数据 | Combined Re-Im Data | 同时用实部和虚部拟合 |
   | 电感处理 | Fitting with Inductance | 高频有感抗时带电感一起拟合；也可以不拟合电感，或直接丢掉感抗点 |
   | 正则化导数 | 1st order | |
   | λ 选择方法 | custom | `custom` 用右边手填的 λ；其余（GCV、mGCV、rGCV、LC、kf、re-im）自动选 λ |
   | λ 数值 | 0.001 | λ 越大曲线越平滑、峰越宽；越小峰越尖，也越容易把噪声拟合成假峰 |
   | RBF 形状控制 / 系数 | FWHM Coefficient / 0.5 | |

   > 比较同一批原位谱时，建议所有谱用同一个 λ（即 `custom`），否则峰高峰宽的变化里会混进 λ 的差别。

3. **③ 导出压缩包**：默认保存在数据文件夹旁边，叫 `<文件夹名>_DRT结果.zip`。可选：
   - **压缩包里同时附上原始数据**
   - **生成原位汇总图表**：把所有谱汇总到一张表和几张图里（联动时自动打开）
   - **同时输出 Origin 脚本**：见[用 Origin 打开 DRT 结果](#用-origin-打开-drt-结果)
4. 点 **开始处理**。处理中按钮变成“停止”，点了以后会在当前文件算完后停下，并把已完成的结果打包。

![DRT 处理完成](images/drt_done.png)

### 输出

```
<文件夹名>_DRT/
├── data_out/xxx_DRT.txt       两列：tau (s)、gamma (Ω)
├── figures/xxx_DRT.png        每条谱的 DRT 图
├── figures/xxx_Nyquist.png    实验点和拟合曲线
├── parameters.txt             本次参数、每个文件用的 λ、失败的文件和原因
├── summary/                   （打开“生成原位汇总图表”时）
│   ├── DRT_all.xlsx / .txt    第一列 tau，其余每列一条谱
│   ├── DRT_overlay_all.png、DRT_overlay_<分组>.png
│   ├── DRT_map.png、DRT_map_log.png
│   └── Nyquist_overlay_all.png
└── origin/                    （打开“同时输出 Origin 脚本”时）
```

汇总图的样子（合成数据）：

| 分组叠加图（按电位着色） | 二维图（横轴 τ，纵轴测量顺序） |
|---|---|
| ![叠加图](images/summary_overlay.png) | ![二维图](images/summary_map.png) |

`DRT_map_log.png` 是同一张二维图换成对数色标，一个大峰把其他峰压得看不见时用它。各条谱频率范围不同时，汇总表和汇总图会插值到统一的 τ 网格（`parameters.txt` 里会写明），每个文件单独的 `xxx_DRT.txt` 不受影响。

## 原位 EIS → DRT 联动

原位 EIS 的 Excel 可以不经手工整理直接做 DRT。在“原位 EIS 分段”页选好 Excel 后，右边“DRT 联动”卡片里有两个按钮，另外普通拆分完成后也能接着送：

| 做法 | 适合 | 结果 |
|---|---|---|
| **拆分并送入 DRT 页面** | 想先看一眼、调参数或只算某一组 | 照常导出分段 ZIP，并生成 `<Excel名>_DRT输入/` 文件夹，自动跳到 DRT 页并填好。可以在“处理分组”里只勾 charge 或 discharge，确认参数后点“开始处理” |
| **一键拆分 + DRT** | 参数已经定好 | 用 DRT 页当前的参数一次做完，得到 `<Excel名>_EIS分段+DRT.zip` |
| 先 **开始拆分并导出 ZIP**，再点提示条里的 **把这次结果送入 DRT →** | 已经拆分过 | 同第一种，不重新读 Excel |

“DRT 联动”卡片里还有两个选项：

- **虚部符号**：默认“自动判断”——绝大多数点为正时认为数据存的是 −Z″，导出时取反；否则保持不变。判断结果会写在日志里。也可以手动指定。
- **DRT 输入只保留 Freq ≥ 阈值 的点**：低频点受扩散或漂移影响大时可以打开，阈值用左边的“频率阈值”。

一键流程的压缩包结构：

```
<Excel名>_EIS分段+DRT/
├── 01_EIS分段/     与单独拆分得到的 ZIP 内容相同
├── 02_DRT输入/     送进 DRT 的三列数据，文件名如 003_discharge_1.8928V.txt（序号_分组_电位）
└── 03_DRT/         DRT 结果，结构同上一节
```

## 用 Origin 打开 DRT 结果

Origin 的项目文件（.opju）是私有格式，只能由 Origin 自己保存，所以程序输出的是一个 **Origin 脚本**。在 DRT 页打开“同时输出 Origin 脚本”，结果里会多一个 `origin/` 文件夹，里面有 `DRT_Origin.py`（自带本次全部结果）和一份用法说明。运行 ECSuite 的电脑不需要装 Origin。

在装有 **Origin 2021 及以上**的电脑上：

1. 解压结果，记下 `DRT_Origin.py` 的完整路径。
2. 打开 Origin，新建一个空项目。
3. 菜单 **Window → Script Window**，输入下面这一行后回车（路径换成你自己的）：

   ```
   run -pyf "D:\你的文件夹\origin\DRT_Origin.py"
   ```

4. 等几秒到十几秒，工作簿和图建好后，自己另存为 `.opju`。

脚本只往当前项目里添加内容，不会新建、关闭或保存项目。得到：

- 工作簿 `DRT`：工作表 all / initial / charge / discharge，第一列 τ，其余每列一条谱，列名是“序号 分组 电位”。
- 工作簿 `Nyquist`：每条谱两列 Z′、−Z″。
- 图 `DRT_all`、各分组的叠加图、`DRT_map` / `DRT_map_log` 二维图、`Nyquist`，配色和样式与 `summary/` 里的 PNG 一致，可以继续在 Origin 里调整。
- 工作簿 `DRT_map`、`DRT_map_log`、`DRT_aux` 是画二维图和色标用的辅助数据（数值在色标下限处截断，没有数据的格子填了一个低于下限的数）。**分析请用工作簿 `DRT` 里的数值。**

## 托盘图标

程序运行时，任务栏右下角的托盘区有 ECSuite 的图标（Windows 11 可能把它收在 **^** 里，可以拖到任务栏上常驻）。

- **左键单击**：显示 / 隐藏主窗口。鼠标停在图标上会显示当前状态，比如“DRT：计算中 12 / 34”。
- **右键菜单**：直接跳到某个页面、切换深色 / 浅色、退出 ECSuite。
- **完成通知**：分段、DRT 等任务做完或出错时，如果主窗口不在前台，会从托盘弹出通知，点通知回到主窗口。
- **关闭窗口时最小化到托盘**（右键菜单里勾选，默认关闭）：勾选后点窗口右上角的 ×，程序和正在进行的计算会在后台继续，要真正退出请用托盘菜单的“退出 ECSuite”。

## CV 分段导出

把东华工作站导出的循环伏安（Multiple CV）Excel 按 Segment 拆开。

![CV 分段导出页](images/cv.png)

输入：第一列里每段以 `SegmentN(循环伏安法(Multiple CV))` 开头，下面是 `E(V)`、`I(A)` 两列。只读第一个工作表。

1. 选择 Excel（`.xlsx`）和输出文件夹。
2. 需要每段的 CV 图就打开“生成每个 Segment 的 CV 图”。
3. 点 **开始处理**。

输出 `<Excel名>.zip`：

```
datas/SegmentN.txt         两列 E(V)、I(A)，带表头
figures/SegmentN.png       （可选）
segment_extrema.xlsx       每段的最大正电流 Max_Pos_I(A) 和最小负电流 Min_Neg_I(A)
```

完成后提示条里有 **用此结果计算扩散系数 →**，会把 `segment_extrema.xlsx` 取出来放到 ZIP 旁边，并跳到扩散系数页填好。

> `segment_extrema.xlsx` 里的“峰电流”是每段电流的最大值和最小值，没有扣基线。峰不明显或基线倾斜较大时，这个数不等于严格意义上的峰电流。

## 扩散系数计算

用 Randles–Ševčík 方程（25 ℃）由不同扫速下的峰电流求扩散系数：

```
i_p = 2.69 × 10⁵ · n^(3/2) · A · C · √(D · v)
```

对 i_p 和 √v 做线性拟合，由斜率反推 D；阳极峰（Max_Pos）和阴极峰（Min_Neg）各算一个。

![扩散系数计算页](images/diffusion.png)

1. **segment_extrema.xlsx**：从 CV 页送过来，或自己选择。
2. **扫速 v 列表**（V/s，空格分隔）和 **对应的 Segment 编号**：两个列表一一对应、个数相同，至少两个点。例如扫速 `0.0001 0.0002 0.0005` 对应 Segment `1 2 3`。
3. **公式参数**：n（电子转移数）、A（电极面积，cm²）、C（浓度，mol/cm³）。
4. 点 **线性拟合并计算扩散系数 D**。左下是拟合式和 D（cm²/s），右边是拟合图；“保存拟合图像…”存成 300 dpi 的 PNG。

> 单位要和公式一致：扫速用 **V/s**（0.1 mV/s 要填 0.0001），浓度用 **mol/cm³**，面积用 **cm²**，否则 D 会差很多个数量级。

## 常见问题

**每次打开 exe 都弹 Windows 安全提示**
按[Windows 弹出安全提示](#windows-弹出安全提示)解除锁定即可。

**DRT 页的按钮一直是“正在加载计算模块…”**
exe 单文件版首次启动较慢，一般十几秒。如果变成“计算模块加载失败”，日志里有具体原因。

**DRT 提示某个文件“无法读成三列数值数据”**
文件不是三列纯数字（比如带了多行表头、列数不对或有空值）。失败的文件和原因会记在 `parameters.txt` 里，其余文件照常计算。

**DRT 的峰是反的，或拟合得很差**
多半是虚部符号反了。DRT 需要容抗为负的 Z″。联动时把“虚部符号”改成“取反”或“保持不变”重试；自己准备的数据请检查第三列的符号。

**分段把充电和放电分错了**
检查“初始段数”。分组只看电位的升降趋势并且只找一个转折点，一个文件里有多圈充放电时不适用，需要按圈拆开再处理。

**一键拆分 + DRT 按钮是灰的**
计算模块还在加载，等 DRT 页的按钮变成“开始处理”即可。

**Origin 里运行脚本没反应或报错**
确认 Origin 是 2021 及以上版本，路径两边有英文双引号，并且用的是 Script Window（不是 Python Console）。

## 引用

### DRT 功能

ECSuite 的 DRT 计算直接使用 [pyDRTtools](https://github.com/ciuccislab/pyDRTtools)（F. Ciucci 课题组，MIT 许可）的代码，仓库里的 `pyDRTtools/` 目录是其原样拷贝，版权声明见 [`pyDRTtools/LICENSE`](../pyDRTtools/LICENSE)。**使用 DRT 结果发表论文、报告或学位论文时，请按 pyDRTtools 的要求引用：**

1. 只要用了 DRT，都要引用：

   Wan, T. H., Saccoccio, M., Chen, C., & Ciucci, F. (2015). Influence of the discretization methods on the distribution of relaxation times deconvolution: implementing radial basis functions with DRTtools. *Electrochimica Acta*, 184, 483–499. https://doi.org/10.1016/j.electacta.2015.09.097

2. “λ 选择方法”用了 `custom` 以外的选项（GCV、mGCV、rGCV、LC、kf、re-im）时，另外引用：

   Maradesa, A., Py, B., Wan, T. H., Effat, M. B., & Ciucci, F. (2023). Selecting the regularization parameter in the distribution of relaxation times. *Journal of the Electrochemical Society*, 170, 030502. https://doi.org/10.1149/1945-7111/acbca4

pyDRTtools 还有贝叶斯置信区间、Hilbert 变换等功能及对应文献，ECSuite 没有用到；完整的引用要求以 [pyDRTtools 的说明](https://github.com/ciuccislab/pyDRTtools#how-to-cite-this-work)为准。

### 其他功能

CV 分段、原位 EIS 分段和扩散系数计算是数据整理和常规公式，没有需要引用的专门文献。
