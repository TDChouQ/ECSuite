# 把 ECSuite 接到 AI 助手里（MCP）

MCP 是 AI 助手连接外部软件的通用接口。配置一次以后，ECSuite 的功能会直接出现在 AI 的工具列表里，你说“帮我把这个文件夹的原位 EIS 做 DRT”，它就能自己调用。

计算和界面、命令行是同一套，同样的设置得到同样的结果。

| 方式 | 适合 |
|---|---|
| 界面（`ECSuite.exe`） | 自己操作 |
| 命令行（`ecsuite-cli.exe 命令 ...`） | 写脚本；能运行命令的 AI 助手 |
| MCP（`ecsuite-cli.exe mcp`） | 经常让 AI 处理数据；不能运行命令的 AI 助手 |

## 配置

先下载 `ecsuite-cli.exe`（v1.13.0 或更新），放在一个固定的位置。下面用 `D:\tools\ecsuite-cli.exe` 举例，换成你自己的路径。

**Claude Code**，在终端运行一次：

```
claude mcp add --scope user ecsuite -- "D:\tools\ecsuite-cli.exe" mcp
```

**Claude 桌面版**，在配置文件 `claude_desktop_config.json` 里加上下面这段，然后重启 Claude。文件里已经有 `mcpServers` 时，只把 `"ecsuite"` 那一项加进去。路径里的 `\` 要写成 `\\`：

```json
{
  "mcpServers": {
    "ecsuite": {
      "command": "D:\\tools\\ecsuite-cli.exe",
      "args": ["mcp"]
    }
  }
}
```

**Cage**：插件在仓库的 [`packaging/cage-plugin/ecsuite`](../packaging/cage-plugin/ecsuite) 文件夹。安装后在插件设置里填 ECSuite 的文件夹：下载版填 `ecsuite-cli.exe` 所在的文件夹，源码版填含 `ecsuite` 和 `.venv` 的文件夹。插件运行的就是这个文件夹里的 ECSuite，更新软件后重新加载插件即可用上新版。

其他支持 MCP 的软件：类型选 stdio，命令填 `ecsuite-cli.exe` 的路径，参数填 `mcp`。

从源码运行时，命令是 `python`，参数是 `-m ecsuite mcp`，并把环境变量 `PYTHONPATH` 设成仓库的文件夹。

不用手动启动它，AI 助手会自己打开和关闭。直接运行 `ecsuite-cli.exe mcp` 会停在那里等 AI 连接，这是正常的。

## 有哪些工具

名字都以 `ecsuite_` 开头，表里省略了：

| 工具 | 作用 |
|---|---|
| `inspect` | 看文件或文件夹是什么数据，可以做什么处理 |
| `schema` | 某个工具的全部参数，包括 DRT、GITT、测试方法的字段和 EIS 电路模板 |
| `cv`、`cv_map`、`cv_kinetics`、`diffusion` | CV 分段、热图、b 值和电容贡献、扩散系数 |
| `eis_split`、`eis_drt`、`drt` | 原位 EIS 分段、DRT |
| `kk`、`fit`、`arrhenius` | KK 检验、等效电路拟合、活化能 |
| `cycler` | 蓝电、新威充放电分析 |
| `method` | 生成辰华、东华、新威、蓝电的测试方法 |
| `show_figure` | 看导出的 PNG，也能看 ZIP 里的 |
| `job` | 取算得久的任务的结果，或停止它 |

工具和命令行的命令一一对应，每条命令的说明见 [cli.md](cli.md)。

## 要注意的

- **数据会给 AI 看到**：ECSuite 自己不联网，但它返回的数值和图会进入你和 AI 的对话。不能外传的数据不要这样处理。
- 原始数据只读。输出已经存在时报错，不覆盖；AI 要覆盖时应当先问你。
- 路径要用绝对路径。AI 在 Linux 环境里看到的 `/e/数据` 会自动换成 `E:\数据`。
- 一次只算一个，后面的排队。45 秒内没算完时先返回任务号，AI 会过一会儿再来取结果。停止任务时，已经写出的文件会留下。
- 结果很长时只返回前面一部分，并注明截短了哪些；完整结果在导出的文件里。
- 生成的测试程序首次使用，请在仪器电脑上逐步核对后再启动。
- 看结果时的注意事项和命令行相同，见 [cli.md](cli.md#看结果时要注意)。
