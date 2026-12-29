# 命令行接口（给 AI 助手和脚本调用）

不开界面也能用 ECSuite 的主要功能：看数据、CV 分段、扩散系数、原位 EIS 分段、DRT、KK 检验、EIS 拟合、活化能、充放电分析、生成测试方法。计算代码和界面是同一套，同样的设置得到同样的结果。

## 怎么运行

| 方式 | 命令 |
|---|---|
| 下载的命令行版（不需要 Python） | `ecsuite-cli.exe <命令> ...` |
| 从源码运行（在仓库目录里） | `python -m ecsuite <命令> ...` |

`ecsuite-cli.exe` 和 `ECSuite.exe` 是两个程序：前者只有命令行，后者只有界面。`ecsuite-cli.exe` 每次启动要先解压，约需几秒；要连续处理很多文件时，尽量在一条命令里多给几个文件。

## 让 AI 助手使用

把下面这段话连同数据的位置发给能运行命令的 AI 助手（路径换成你自己的）：

> 用 `D:\tools\ecsuite-cli.exe` 处理我的电化学数据。先运行 `ecsuite-cli.exe schema` 看有哪些命令和参数，再用 `inspect` 看数据是什么，然后选合适的命令（`schema 命令名` 只看这一个命令的说明）。每条命令在 stdout 输出一个 JSON，`ok` 为 false 时看 `error.message`。结果放到新文件夹里，不要改原始数据。结果里的 warnings 要告诉我。

常用的话，可以把 ECSuite 接成 AI 助手的工具（MCP），AI 不用再自己拼命令，见 [mcp.md](mcp.md)。

## 约定

- **stdout 只有一个 JSON 对象**（UTF-8）；日志和进度走 stderr，加 `--quiet` 关掉。
- 成功时 `ok` 为 true，`outputs` 是写出的文件，`result` 是结果，`warnings` 是要注意的问题。失败时 `ok` 为 false，原因在 `error.message`。
- 退出码：0 成功，1 运行出错（文件不存在、输出已存在、参数值不合理等），2 命令写法错误（没有这个命令或选项）。
- 算不出来的数是 `null`，不会写成 0。
- 原始数据只读。输出已经存在时报错，不覆盖；确实要覆盖时加 `--overwrite`。
- 有图的命令（`cv-map`、`cv-kinetics`、`eis-drt`、`drt`、`kk`、`fit`、`arrhenius`、`cycler`）可以加 `--paper pdf`、`--paper svg` 或 `--paper pdf,svg`，每张图再存一份论文尺寸的矢量图，文件名带 `_论文图`。
- `cv-kinetics`、`eis-drt`、`drt`、`fit`、`cycler` 的压缩包里有 `数据处理方法说明.txt`，是按这次设置写的方法描述。
- `fit`、`kk`、`arrhenius`、`cycler`、`diffusion` 不给 `-o` 时只返回结果，不写文件；其他要写文件的命令必须用 `-o` 指定输出文件夹。

每条命令都能用的选项：

| 选项 | 作用 |
|---|---|
| `--quiet` | 不输出日志 |
| `--json-file 文件` | 把同一份 JSON 另存成 UTF-8 文件 |
| `--ascii` | 中文写成 `\uXXXX`，终端编码不是 UTF-8、中文显示成乱码时用 |
| `--overwrite` | 允许覆盖已有的输出 |
| `--debug` | 出错时在 stderr 输出详细的错误位置 |

## 命令一览

| 命令 | 作用 |
|---|---|
| `schema [命令]` | 列出所有命令、参数、默认值、可选值，EIS 电路模板，各种 `--set` 能用的字段 |
| `inspect 路径...` | 看文件或文件夹是什么数据、有几条谱 / 几圈、可以用哪些命令 |
| `cv 文件... -o 文件夹` | CV 分段，出图，汇总峰电流；多个辰华文件按扫速合并 |
| `cv-map 文件... -o 文件夹` | 不同扫速 CV：每个扫速选一圈，画热图（PNG、Excel、Origin 脚本）；`--list` 只看各圈 |
| `cv-kinetics 文件... [-o 文件夹]` | 不同扫速 CV：峰电流扣基线、b 值、电容贡献；不给 `-o` 时只返回结果 |
| `diffusion 极值表 --v ... --seg ... --n --area --conc` | Randles–Ševčík 扩散系数 |
| `eis-split 数据 -o 文件夹` | 原位 EIS 分段，导出 txt 和 DRT 输入文件夹 |
| `eis-drt 数据 -o 文件夹` | 原位 EIS 分段 + DRT，一次做完 |
| `drt 文件夹 -o 文件夹` | 对文件夹里的三列阻抗数据批量算 DRT |
| `kk 数据... [-o 文件夹]` | KK 检验：看阻抗数据自身是否一致，只标记，不删点 |
| `fit 数据... [-o 文件夹]` | EIS 等效电路拟合；加 `--check` 同时做 KK 检验，并和 DRT 峰面积对照 |
| `arrhenius --t ... --r ... [-o 文件夹]` | 由不同温度下的电阻求活化能 |
| `cycler 文件... [-o 文件夹]` | 蓝电 `.cex`、新威 `.ndax / .nda` 充放电分析 |
| `method insitu\|cv\|battery -o 文件夹` | 生成辰华、东华、新威、蓝电的测试方法文件 |

参数的完整说明以 `schema` 的输出为准，下面是常用写法。

## 例子

看数据是什么：

```
ecsuite-cli.exe inspect "D:\data\insitu.xlsx" "D:\data\cell1.ndax"
```

原位 EIS 一步做到 DRT：

```
ecsuite-cli.exe eis-drt "D:\data\insitu.xlsx" --initial 2 -o "D:\out"
```

放电和充电分两次测的数据，按测量先后合并。`--part` 后面是路径、初始段数、方向（`auto` / `charge` / `discharge` / `initial`）：

```
ecsuite-cli.exe eis-drt --part "D:\data\放电.xlsx" 2 discharge --part "D:\data\充电.xlsx" 0 charge -o "D:\out"
```

不同扫速 CV 的热图。东华文件要按测量顺序给扫速（mV/s）和每个扫速的圈数，辰华的扫速从文件读；`--pick` 选 `last`、`first` 或第几圈，也可以用 `--segs` 直接指定 Segment：

```
ecsuite-cli.exe cv-map "D:\data\cv.xlsx" --list
ecsuite-cli.exe cv-map "D:\data\cv.xlsx" --rates 0.1 0.2 0.5 1 --counts 3 2 2 2 --pick last -o "D:\out"
```

b 值和电容贡献，选圈的参数和 `cv-map` 一样，至少 3 个扫速。自动认错峰时用 `--ox-range`、`--red-range` 给出峰所在的电位范围（V）。`b.*.raw` 是文献通用的 b 值（实测峰电流），`baseline_corrected` 只作参考。结果里 `capacitive_quality` 是 `bad` 时，不要引用电容贡献：

```
ecsuite-cli.exe cv-kinetics "D:\data\cv.xlsx" --rates 0.1 0.2 0.5 1 --counts 3 2 2 2 -o "D:\out"
ecsuite-cli.exe cv-kinetics "D:\data\cv.xlsx" --rates 0.1 0.2 0.5 1 --counts 3 2 2 2 --ox-range 3.3 3.8
```

EIS 拟合：先拟合第 1～3 条看看，再全部拟合并导出：

```
ecsuite-cli.exe fit "D:\data\insitu.xlsx" --circuit double_wo --select 1-3
ecsuite-cli.exe fit "D:\data\insitu.xlsx" --circuit double_wo -o "D:\out"
```

先检查数据，再拟合并和 DRT 对照（`result.spectra[].kk`、`result.spectra[].drt_compare`）：

```
ecsuite-cli.exe kk "D:\data\insitu.xlsx"
ecsuite-cli.exe fit "D:\data\insitu.xlsx" --circuit double_wo --check -o "D:\out"
```

活化能：温度用 °C，每组电阻写一个 `--r`，个数和温度一样多：

```
ecsuite-cli.exe arrhenius --t 5 15 25 35 45 --r 90 48 27 16 10 --r 12 9 7 5.5 4.4 --names Rct Rsei -o "D:\out"
```

充放电分析，手动给质量（mg）和电极面积（cm²），并返回逐圈的表（圈数多时 JSON 会很长，只看概况就去掉 `--per-cycle`）：

```
ecsuite-cli.exe cycler "D:\data\cell1.ndax" --mass-mg 1.52 --area 1.13 --per-cycle -o "D:\out"
```

生成新威倍率程序，先预览再写文件：

```
ecsuite-cli.exe method battery --instrument neware --params rate.json --dry-run
ecsuite-cli.exe method battery --instrument neware --params rate.json -o "D:\out"
```

`rate.json`：

```json
{"program": "rate", "first": "discharge", "v_low": 0.01, "v_high": 2.0,
 "mass_mg": 1.5, "spec_cap": 372, "rates": [0.1, 0.2, 0.5, 1, 2], "per_rate": 5}
```

少量参数也可以直接写 `--set 名字=值`，列表按 JSON 写，如 `--set "rates=[0.1,0.5]"`。有些终端会吃掉引号，参数多时用 `--params` 更稳。

## 看结果时要注意

- **EIS 拟合**：顶层的 `warnings` 只说有几条谱要注意，每条谱都要看 `status` 和 `warnings`。电阻看 `resistances`，里面的 `f_c`（特征频率）和 `C_eff`（Hsu–Mansfeld 公式）就是这个电阻所在的弧的；`params`、`derived` 按电路里的位置编号。Rsei、Rct 是在每条谱内部按频率排的名字，相邻电位之间突然变化时先比较 `f_c`，差很多就不是同一个过程。
- **KK 检验**：`level` 有三种：未发现问题、低频要小心（扩散没测完整或缓慢变化，分不开）、残差偏大。10% 左右的缓慢变化查不出来，“未发现问题”不能说成数据一定可靠。
- **和 DRT 对照**：`相差 (%)` 为 `null` 表示这条弧无法核对，不是一致。顶层 `warnings` 里出现名称跳变时，要先按提示调整 Rsei、Rct 再画趋势。
- **活化能**：结果要连同 `form`（1/R 或 T/R）一起报告，两种写法差约 2.5 kJ/mol。
- **充放电分析**：文件里没有质量时只能算 mAh，用 `--mass-mg` 给出质量。
- **测试方法**：生成的程序首次使用，请在仪器电脑上逐步核对后再启动。
- **DRT**：用 DRT 结果发表时要引用 pyDRTtools 的文献，见[教程](tutorial.md#引用)。
