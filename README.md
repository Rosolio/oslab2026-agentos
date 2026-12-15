# AgentOS 课程资料整理系统

操作系统设计与实现（2026 秋）期末大作业。AgentOS 接收 PDF、TXT 或 Markdown 资料，提取文本后生成知识点摘要和复习题，并将报告保存为 Markdown。

任务、分块结果、检查点和事件记录保存在 SQLite。系统采用单机、单 Agent、单执行槽位设计，提供分块轮转调度、崩溃恢复、可选本地 OCR、Local 与 DeepSeek 模型后端，以及 Tkinter GUI。

## 快速开始

在 Windows PowerShell 中进入项目目录：

```powershell
cd "E:\大三上\操作系统设计与实现\AgentOS-fork"
```

使用本地规则模型处理资料，无需 API Key：

```powershell
$env:AGENTOS_MODEL = "local"
py -m agentos submit "E:/课程资料/lecture.pdf"
py -m agentos run
py -m agentos status
py -m agentos show 1
```

打开 GUI：

```powershell
$env:AGENTOS_MODEL = "local"
py -m agentos gui
```

如果项目使用了虚拟环境，例如为了启用 OCR 安装了 PyMuPDF，请统一用该虚拟环境中的 Python 启动：

```powershell
.\.venv\Scripts\python.exe -m agentos gui
```

GUI 中可以添加资料、处理队列、查看状态和日志、打开报告以及删除非运行中任务。窗口包含任务统计卡片，任务表和日志面板的分隔线可以拖动调整。GUI 关闭后，SQLite 中的任务和结果仍然保留。

默认数据库为项目目录下的 `agentos.db`，报告保存在 `workspace/`。可以通过 `AGENTOS_DB` 和 `AGENTOS_WORK` 环境变量分别指定数据库和报告目录。数据库、报告和调度器锁文件已加入 `.gitignore`。

## 选择模型

### Local

Local 是离线、确定性的轻量规则模型，不调用网络、不需要密钥。它通过简单句子排序生成摘要，并用模板生成复习题。适合演示任务队列、恢复和报告流程。它不是本地大语言模型，对中文材料的理解质量有限。

CLI：

```powershell
$env:AGENTOS_MODEL = "local"
py -m agentos run
```

GUI：启动前设置同一个环境变量，再点击“处理队列”：

```powershell
$env:AGENTOS_MODEL = "local"
py -m agentos gui
```

### DeepSeek API

DeepSeek 用于根据提取出的文本生成摘要和复习题。默认模型为 `deepseek-chat`，可通过 `DEEPSEEK_MODEL` 更换。项目使用 DeepSeek 的 Chat Completions HTTP 接口，不需要安装额外的 DeepSeek Python SDK。

CLI 使用方式：

```powershell
$env:AGENTOS_MODEL = "deepseek"
py -m agentos submit "E:/课程资料/lecture.pdf"
py -m agentos run
```

运行队列时，CLI 会隐藏提示输入 DeepSeek API Key，并先验证密钥。API Key 无效或网络不可用时会显示错误。

GUI 使用方式：

```powershell
$env:AGENTOS_MODEL = "deepseek"
py -m agentos gui
```

点击“处理队列”后，GUI 会弹出掩码输入框，随后显示 API Key 验证状态。也可以在启动程序前设置 `DEEPSEEK_API_KEY` 环境变量，设置后程序不再弹出输入框。密钥只在进程内存中使用，不写入 SQLite、日志或报告。

PDF 文件由 AgentOS 在本地提取文字，DeepSeek API 接收文字分块，不直接接收 PDF 文件。使用 DeepSeek 时需要联网，提交的文档文本会发送到 DeepSeek 服务，调用可能产生费用。

如果已有失败任务，内容哈希去重会复用原任务。删除该失败任务后重新提交，才能重新处理同一份文件：

```powershell
py -m agentos status
py -m agentos delete <任务编号>
py -m agentos submit "E:/课程资料/lecture.pdf"
py -m agentos run
```

### Anthropic API

保留 Anthropic 后端。需安装 `anthropic` 包并设置 `ANTHROPIC_API_KEY`，再设置 `AGENTOS_MODEL=anthropic`。模型 ID 可通过 `AGENTOS_MODEL_ID` 配置。

## PDF 解析与 OCR 准备

常规文字 PDF 通常不需要 OCR。AgentOS 依次尝试 `pypdf`、系统 `pdftotext` 和内置轻量解析器。若页面是扫描图，或 PDF 的文字映射损坏，才会尝试 OCR。加密 PDF 需先自行解锁。

本项目的 OCR 由 PyMuPDF 和 Tesseract 配合完成：

- PyMuPDF 将 PDF 页面渲染为图像。
- Tesseract 识别图像中的文字。
- AgentOS 将识别结果分块，再交给所选模型生成内容。

PyMuPDF 安装在项目虚拟环境中。由于部分 Python 安装由 uv 管理，推荐在项目目录创建虚拟环境：

```powershell
uv venv .venv
uv pip install --python .venv\Scripts\python.exe pymupdf
```

如果没有 `uv`，可以使用 Python 自带的虚拟环境：

```powershell
py -m venv .venv
.\.venv\Scripts\python.exe -m pip install pymupdf
```

Tesseract 是独立的 Windows 程序，不会随 PyMuPDF 一起安装。可从 [UB Mannheim 的 Tesseract 安装页面](https://github.com/UB-Mannheim/tesseract/wiki)下载 64 位安装器。安装时选择简体中文 `chi_sim` 和英文 `eng` 语言数据，并将安装目录加入 Windows `PATH`。默认目录通常是 `C:\Program Files\Tesseract-OCR`。

安装完成后重新打开 PowerShell，验证程序和语言包：

```powershell
Get-Command tesseract
tesseract --version
tesseract --list-langs
```

语言列表需要包含 `chi_sim` 和 `eng`。如果 `Get-Command` 找不到程序，先确认 `C:\Program Files\Tesseract-OCR\tesseract.exe` 是否存在，再将 `C:\Program Files\Tesseract-OCR` 加入 `PATH`。只对当前 PowerShell 临时生效的命令是：

```powershell
$env:Path += ";C:\Program Files\Tesseract-OCR"
```

安装 OCR 依赖后，AgentOS 会在普通解析方式没有得到可用文本时自动尝试 OCR。错误信息会说明缺少 PyMuPDF、Tesseract 或语言数据。模糊页面、表格、公式和复杂排版仍可能需要人工核对。

如果 PyMuPDF 安装在 `.venv` 中，CLI 和 GUI 都要使用虚拟环境的 Python：

```powershell
.\.venv\Scripts\python.exe -m agentos submit "E:/课程资料/lecture.pdf"
.\.venv\Scripts\python.exe -m agentos run
.\.venv\Scripts\python.exe -m agentos gui
```

## 调度、SQLite 与恢复

### 分块轮转

最初版本按 FIFO 处理完整任务。当前版本仍按任务入队顺序选择就绪任务，但把一个摘要块或复习题块作为一个调度时间片。完成一个分块后，任务回到就绪队列尾部，其他任务可以先运行。该策略是单执行槽位下的协作式 RR，不会在一次模型调用中途抢占。

`run --limit N` 的 N 表示最多执行 N 个时间片。通常直接运行 `py -m agentos run` 会处理队列，直到没有就绪或等待重试的任务。

### 结果、日志和检查点事务

每个摘要或复习题分块完成时，SQLite 在同一事务中提交：

- 分块摘要或复习题结果。
- 表示该分块已完成的检查点。
- `chunk_complete` 完成事件。
- 将任务重新排入就绪队列尾部的状态更新。

事务要么全部提交，要么全部回滚，避免“日志或检查点显示完成，但结果没有保存”。模型调用成功事件在调用返回时单独记录，所以若模型返回后、分块事务提交前进程中断，该分块可能再次调用。事务提交后中断则该块会保留，不会因检查点不一致而重做。

### 调度器进程锁

处理同一 SQLite 数据库时，CLI、GUI 和 watch 共用一个操作系统排他锁。锁在启动恢复和调度期间持有，避免两个调度器同时恢复或处理相同任务。Windows 使用 `msvcrt` 锁，Linux/macOS 使用 `flock`。锁文件是数据库旁边的 `*.scheduler.lock` 文件，进程退出或崩溃后由操作系统释放，文件本身可以留在磁盘上。

### 其他恢复能力

- 任务阶段和分块结果持久化，启动时将遗留的 `running` 任务恢复到队列。
- 内容 SHA-256 去重，处理前后检查源文件版本。
- 模型调用在可终止的隔离子进程中运行，支持超时、内部重试和任务级延迟重试。
- 单个坏文件或失败任务不会阻塞其他就绪任务。
- 报告使用临时文件和原子替换写入。
- `watch` 每两秒轮询指定目录第一层，文件大小和修改时间连续两次未变化后入队。可使用 `--interval` 修改间隔，Ctrl+C 停止。

## CLI 命令

```powershell
py -m agentos submit <文件路径...>  # 提交资料
py -m agentos run                  # 调度队列
py -m agentos run --limit 1        # 运行一个时间片
py -m agentos status               # 查看状态和分块进度
py -m agentos logs [任务编号]      # 查看运行日志
py -m agentos show <任务编号>      # 查看报告
py -m agentos delete <任务编号>    # 删除非运行中任务
py -m agentos watch <目录路径>     # 监视目录并自动提交资料
py -m agentos gui                  # 打开桌面界面
py -m agentos demo                 # 故障恢复演示
```

若从 GUI 启动后还要在同一个 PowerShell 窗口输入命令，可以将 GUI 独立启动：

```powershell
Start-Process -FilePath py `
  -ArgumentList @('-m', 'agentos', 'gui') `
  -WorkingDirectory (Get-Location)
```

## 迭代记录

### 第一轮迭代

- 增加 `watch`、任务级延迟重试、PDF 多级文本提取、输入文件版本检查、报告查看命令和任务进度展示。
- 增加模型调用超时隔离、Tkinter GUI、非运行中任务删除和自动化回归测试。

### 后续迭代

- 将完整任务 FIFO 改为以摘要块和复习题块为时间片的协作式 RR。
- 将分块结果、完成检查点、完成事件和重新排队状态放进同一 SQLite 事务。
- 为共享数据库的调度器增加跨进程锁。
- 增加 DeepSeek API 后端、API Key 预验证和本地 Tesseract OCR 回退。
- 重整 GUI 的标题区、操作区、任务统计卡片、任务表和可拖动日志面板。
- 将 SQLite 数据库、报告、虚拟环境和调度器锁文件加入 Git 忽略范围。

项目仍遵循单机、单 Agent、单执行槽位范围。扫描件 OCR 是可选本地能力。加密 PDF、多 Agent 通信、分布式调度和向量记忆不在当前实现范围内。

## 测试与人工演示

标准库回归测试：

```powershell
py -m unittest discover -v
```

FIFO/RR 调度、事务中断边界、进程锁、GUI 操作、DeepSeek API 和 OCR 的人工验证步骤见 [test.md](test.md)。DeepSeek 和 OCR 场景分别需要可用的 API Key 和本地 OCR 依赖。
