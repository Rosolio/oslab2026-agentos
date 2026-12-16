# AgentOS 课程资料整理系统

南京大学《操作系统设计与实现》2026 秋季学期期末项目。提交 PDF、TXT 或 Markdown 后，AgentOS 在本机提取文字，分块生成知识点摘要和复习题，最后输出 Markdown 报告。可以用命令行（CLI）或桌面界面（GUI）操作同一批任务。

**系统如何处理一份课件？** 一份资料对应一个任务，一个任务拆成多个文本块，每次读取、模型尝试和报告发布都有独立的操作记录。调度器据此决定谁可以运行、谁在等待，以及中断后从哪里继续。

[本轮更新](#本轮更新) · [快速开始](#快速开始) · [PDF 与 OCR](#pdf-与-ocr) · [环境变量](#环境变量) · [模型与审批](#模型与审批) · [五大模块](#五大模块) · [命令速查](#命令速查) · [故障排查](#故障排查) · [测试与演示](#测试与演示)

[详细测试手册](test.md)

## 本轮更新

第三次迭代以提交 `6028c42` 为基线。初版按 FIFO 处理完整文档。此前的迭代已加入目录监视、故障恢复、超时隔离、GUI 和任务删除，到 `6028c42` 已支持单执行槽的分块轮转（RR）、分块事务、调度器进程锁、DeepSeek 和本地 OCR。

| 主题 | `6028c42` 时的行为 | 本轮改动 |
| --- | --- | --- |
| 阻塞与唤醒 | 模型调用返回后才能调度下一份资料 | 请求发出后任务进入 `blocked`。其他任务可以继续，完成通知唤醒原任务，默认最多 3 个请求同时在途 |
| 资源配额与预算 | 限制单次超时和重试轮数 | 按任务累计模型尝试次数、执行秒数和在线 Token。预算不足就暂停，追加后从原进度继续 |
| 权限与人工审批 | 选择在线模型后直接处理文本 | 按任务和模型审批外发。用户可拒绝、转本地或稍后处理。报告覆盖另行授权 |
| 未决操作核验 | 文件写入和数据库登记之间可能中断 | 先登记发布计划，再核验路径和哈希。在线请求结果不明时等待人工确认，防止无意重发 |
| 更细粒度的执行记录 | 从任务、分块、事件和检查点看进度 | 新增 `operations` 表和 `ops` 命令，可追踪每次请求、重试、超时、审批和发布。模型成功事件也与结果一起提交 |
| PDF 和 OCR | PyMuPDF 只负责为 OCR 渲染页面，Tesseract 依赖 PATH | 优先用 PyMuPDF 读文字层，Windows 上额外查找常用安装目录，补充语言包和路径诊断 |
| CLI 与 GUI | 用户从任务状态和日志判断进展 | CLI 给出操作提示。GUI 高亮待处理项、自动弹窗、验证后复用会话密钥并自动续跑，输入框按内容和缩放留足按钮空间 |
| 兼容与验证 | 故障演示依赖平台信号 | 旧库自动补列建表，演示固定使用 Local，统一 UTF-8 输出和跨平台强制退出。新增发布中断注入、PDF、审批窗口及系统回归用例 |

<details>
<summary>前几次迭代如何走到这里</summary>

- **第一轮（`34525b8`）** 在单机原型上增加目录监视、延迟重试、PDF 多级提取、源文件版本校验、进度和报告查看。
- **桌面版（`38b1484`）** 增加 Tkinter 界面、任务删除、模型调用超时隔离和回归测试。
- **分块轮转版（`6028c42`）** 把整份文档的 FIFO 调度改为按摘要块或出题块轮转。把块结果、完成事件、检查点和回队状态放进同一事务，为共享数据库添加调度器进程锁，并接入 DeepSeek、密钥验证和 OCR。GUI 加入统计卡片与可拖动的日志面板。
- **本轮** 保留上述机制，进一步让等待模型的任务让出调度机会，并为外发、预算和文件发布增加可核对的记录与人工决定。

</details>

### 从提交到报告

```text
手动提交 submit / GUI 添加资料 / watch 发现稳定文件
  → 按 SHA-256 去重，任务进入就绪队列
  → 本地提取文本，必要时 OCR，切成文本块
  → 选择下一个缺少的结果，先完成所有摘要，再逐块生成复习题
  → 在线外发先核对授权，再检查任务预算
  → 派发一次模型请求，当前任务等待，调度器可处理其他任务
  → 收到结果，事务提交内容、用量、完成记录和队尾位置
  → 仍有缺失结果就继续轮转，全部完成后核验并发布报告
```

例如，`Lab0-交叉编译.pdf` 若切成 **5 块**，通常需要 5 次摘要和 5 次出题。若用 Local 时第 3 块摘要首次超时后重试成功，仍然只保存一份该块摘要，但两次尝试各有操作号，都会消耗调用额度。`run` 显示的时间片数还包括审批暂停、预算检查和报告发布，可能大于模型调用次数。

## 快速开始

以下示例使用 Windows PowerShell，在包含 `agentos` 子目录的仓库根目录执行。按步骤运行对应代码块。已有 `.venv` 时直接使用，不必重新创建或激活。

### 准备 Python

```powershell
Set-Location "E:\大三上\操作系统设计与实现\AgentOS-fork"
Test-Path .\.venv\Scripts\python.exe
```

若返回 `False`，从下列方式中选一种。若返回 `True`，可以跳到环境检查。使用 uv 管理的 Python 遇到 `externally-managed-environment` 时，安装到项目虚拟环境即可。Local 处理纯文本只需 Python 标准库，GUI 还需要 Tkinter。

**使用 uv**

```powershell
uv venv .venv
uv pip install --python .\.venv\Scripts\python.exe pymupdf pypdf
```

**使用 Python 自带的 venv**

```powershell
py -m venv .venv
.\.venv\Scripts\python.exe -m pip install pymupdf pypdf
```

若已有虚拟环境但缺少 PDF 包，只执行对应的安装行。本文后续命令统一使用 `.venv` 里的解释器，避免 `py` 启动另一个没有依赖的 Python。

```powershell
.\.venv\Scripts\python.exe -c "import sys, tkinter, pymupdf; print(sys.executable); print('Tk', tkinter.TkVersion); print(pymupdf.__file__)"
.\.venv\Scripts\python.exe -m agentos --help
```

### 先用 Local 跑通

**GUI** 适合日常操作。Local 使用离线规则抽取句子、套用模板出题，无需网络或 API Key。生成质量受原文和规则限制。

```powershell
$env:AGENTOS_MODEL = "local"
.\.venv\Scripts\python.exe -m agentos gui
```

点击“添加资料”选文件，再点“处理队列”。选中任务查看日志，点“操作明细与审批”查看每次尝试，双击已完成任务打开报告。希望继续在同一个 PowerShell 输入命令时，可改用下面的独立启动方式。

```powershell
Start-Process -FilePath (Resolve-Path .\.venv\Scripts\python.exe).Path -ArgumentList @("-m", "agentos", "gui") -WorkingDirectory (Get-Location).Path
```

**CLI** 适合观察调度。`submit` 只入队，`run` 会处理当前数据库中的就绪任务。第一次试用建议另开一个 PowerShell，在仓库根目录运行下面的隔离示例。它会新建临时数据库，不影响已有任务。

```powershell
$demoRoot = Join-Path $env:TEMP ("agentos-" + [guid]::NewGuid().ToString())
New-Item -ItemType Directory -Path $demoRoot | Out-Null
$env:AGENTOS_DB = Join-Path $demoRoot "tasks.db"
$env:AGENTOS_WORK = Join-Path $demoRoot "reports"
$env:AGENTOS_MODEL = "local"
Set-Content -LiteralPath (Join-Path $demoRoot "A.txt") -Value "A scheduler selects a ready task." -Encoding utf8
Set-Content -LiteralPath (Join-Path $demoRoot "B.txt") -Value "A pipe carries data between processes." -Encoding utf8
.\.venv\Scripts\python.exe -m agentos submit "$demoRoot\A.txt" "$demoRoot\B.txt"
.\.venv\Scripts\python.exe -m agentos run
.\.venv\Scripts\python.exe -m agentos status
.\.venv\Scripts\python.exe -m agentos ops 1
.\.venv\Scripts\python.exe -m agentos show 1
```

默认配置下两份资料均应为 `done`，各完成 1 次摘要和 1 次出题，在线 Token 为 0。关闭测试终端，或执行下面的命令退出临时配置。文件会保留在 `$demoRoot`。

```powershell
Remove-Item Env:AGENTOS_DB, Env:AGENTOS_WORK, Env:AGENTOS_MODEL -ErrorAction SilentlyContinue
```

### 数据在哪里

- 默认状态库为仓库根目录的 `agentos.db`，报告形如 `workspace/001_report.md`。GUI、CLI 和 `watch` 要使用相同的 `AGENTOS_DB` 与 `AGENTOS_WORK`。跨终端使用时建议设置绝对路径。
- 升级旧库前建议关闭旧调度器、备份数据库。首次打开会增加操作表和缺失字段，保留旧记录。旧任务从升级后开始计量，历史调用不会反推为新用量。
- SQLite 保存路径、原文分块和生成结果。默认数据库、`workspace/`、`.venv/`、`.demo/` 和 `*.scheduler.lock` 已在 `.gitignore` 中。自定义目录或其他文件名请用 `git status --short` 检查，避免上传资料或密钥。

## PDF 与 OCR

**先把文件读成文字，再交给模型。** OCR 是从图片中识别文字的技术，Tesseract 是实现这项技术的独立程序。PyMuPDF 是 Python 包，既能提取 PDF 文字层，也能渲染图片。DeepSeek 接收的是提取出的文本块，不接收原始 PDF，输入 API Key 不能修复本地读取错误。

| 顺序 | 方法 | 需要的环境 |
| --- | --- | --- |
| 1 | PyMuPDF 直接读取文字层 | 当前 Python 可 `import pymupdf` |
| 2 | `pypdf` 提取文本 | 当前 Python 已安装 `pypdf` |
| 3 | `pdftotext -layout` | 可从 PATH 调用的外部程序，可选 |
| 4 | 内置轻量解析器 | 无额外依赖，适用范围有限 |
| 5 | PyMuPDF 渲染页面，Tesseract 识别中英文 | PyMuPDF、Tesseract、`chi_sim` 和 `eng` |

程序逐种尝试，接受去掉首尾空白后至少 20 个字符且未发现异常字符的候选文本。前四种方法都没有得到可用结果时才启用 OCR。OCR 按页处理，每页超时上限为 90 秒。**判定以整份 PDF 为单位**，混合了文字页和扫描页的资料可能漏掉图片里的内容。加密 PDF 需先解锁，表格、公式和低清晰度图片应人工核对。

### 安装与验证 Tesseract

1. 在 Windows 上可从 [UB Mannheim 的 Tesseract 安装说明](https://github.com/UB-Mannheim/tesseract/wiki)获取安装器。可使用默认目录 `C:\Program Files\Tesseract-OCR`，也可自选目录。
2. 安装简体中文 `chi_sim` 和英文 `eng` 数据。若已安装，先检查输出，缺少哪种再补哪种。语言文件通常位于安装目录的 `tessdata` 下。
3. 以下命令分别检查程序文件、可执行性、语言包和 **AgentOS 实际能找到的路径**。自定义安装时修改首行。

```powershell
$ocrDir = "C:\Program Files\Tesseract-OCR"
$ocrExe = Join-Path $ocrDir "tesseract.exe"
Test-Path -LiteralPath $ocrExe
& $ocrExe --version
& $ocrExe --list-langs
.\.venv\Scripts\python.exe -c "from agentos.pdf import _find_tesseract; print(_find_tesseract())"
```

`Get-Command tesseract` 主要反映当前终端的命令查找结果。AgentOS 会先查 PATH，在 Windows 上还会依次检查 `ProgramFiles`、`ProgramW6432`、`ProgramFiles(x86)` 下的 `Tesseract-OCR`，以及 `%LOCALAPPDATA%\Programs\Tesseract-OCR`。如果最后一行已输出正确的可执行文件路径，AgentOS 就能定位程序。还需确认 PyMuPDF 和两种语言包可用。只有在其他工具也要直接调用它，或安装目录未被找到时，才需要配置 PATH。

## 环境变量

程序启动时继承父进程的环境。**安装在默认目录、写入永久 PATH、当前终端能找到命令**是三件不同的事。下面三种设置按需选用，目录请换成实际安装位置。PATH 中添加的是包含 `tesseract.exe` 的**目录**。

### 单次启动

只让本次启动的 GUI 及其子进程使用该路径。关闭 GUI 后即使运行出错也会恢复原终端的 PATH。

```powershell
$originalPath = $env:Path
try {
    $env:Path = "C:\Program Files\Tesseract-OCR;$originalPath"
    .\.venv\Scripts\python.exe -m agentos gui
} finally {
    $env:Path = $originalPath
}
```

### 当前 PowerShell 窗口

适合本次工作中连续执行多条命令。关闭当前终端后失效。已启动的 GUI 需要从这个终端重新打开。

```powershell
$ocrDir = "C:\Program Files\Tesseract-OCR"
if (($env:Path -split ";") -notcontains $ocrDir) {
    $env:Path = "$ocrDir;$env:Path"
}
Get-Command tesseract | Select-Object -ExpandProperty Source
tesseract --list-langs
```

### 永久配置用户 PATH

使用**图形界面**时，按 `Win + R`，输入 `sysdm.cpl`，依次打开“高级”→“环境变量”→“用户变量”→“Path”→“编辑”→“新建”。粘贴 `C:\Program Files\Tesseract-OCR`，逐层确定。仅为自己配置时选用户变量即可。系统变量作用于所有用户，通常需要管理员权限。

也可以使用 **PowerShell** 完成相同设置。下面只读取并追加当前用户自己的 Path，保留原有条目，重复运行不会重复添加相同目录。不要将合并了系统项和临时项的 `$env:Path` 整段写回用户变量。

```powershell
$ocrDir = "C:\Program Files\Tesseract-OCR"
if (-not (Test-Path -LiteralPath (Join-Path $ocrDir "tesseract.exe") -PathType Leaf)) {
    throw "请先检查 Tesseract 安装目录"
}
$userPath = [Environment]::GetEnvironmentVariable("Path", "User")
$entries = @($userPath -split ";" | ForEach-Object { $_.Trim().Trim('"').TrimEnd('\') })
if ($entries -notcontains $ocrDir.TrimEnd('\')) {
    $newPath = if ([string]::IsNullOrWhiteSpace($userPath)) { $ocrDir } else { "$userPath;$ocrDir" }
    [Environment]::SetEnvironmentVariable("Path", $newPath, "User")
}
```

完成后重新打开 PowerShell。使用 VS Code 或 Windows Terminal 时，若新标签页仍看不到变量，请完全退出并重启宿主应用。验证时对照下面三行，分别看持久化用户设置、当前进程选中的程序及其实际语言包。

```powershell
[Environment]::GetEnvironmentVariable("Path", "User") -split ";" | Where-Object { $_ -match "Tesseract" }
Get-Command tesseract | Select-Object -ExpandProperty Source
tesseract --list-langs
```

### 模型和其他项目变量

同样的作用域也适用于 `AGENTOS_MODEL`、`AGENTOS_CONCURRENCY` 等配置。以模型选择为例，以下是独立操作，按需要执行。永久设置只影响之后继承新环境的进程。更换模型后请重新启动 GUI。

| 需求 | PowerShell 命令 |
| --- | --- |
| 当前终端使用 DeepSeek | `$env:AGENTOS_MODEL = "deepseek"` |
| 当前终端切回 Local | `$env:AGENTOS_MODEL = "local"` |
| 为当前用户永久设置默认模型 | `[Environment]::SetEnvironmentVariable("AGENTOS_MODEL", "local", "User")` |
| 删除上述永久设置 | `[Environment]::SetEnvironmentVariable("AGENTOS_MODEL", $null, "User")` |
| 移除当前终端的设置 | `Remove-Item Env:AGENTOS_MODEL -ErrorAction SilentlyContinue` |

建议使用程序的掩码输入框或 CLI 隐藏输入提供密钥，避免将 API Key 写入 README、仓库、命令历史或永久用户变量。

## 模型与审批

### Local 与在线服务如何选择

| 后端 | 选择方法 | 适合场景 |
| --- | --- | --- |
| Local | `AGENTOS_MODEL=local`，默认值 | 离线生成、课程演示、故障注入，无在线费用 |
| DeepSeek | `AGENTOS_MODEL=deepseek`，`DEEPSEEK_MODEL` 默认 `deepseek-chat` | 根据文字内容生成摘要和题目，使用 HTTP 接口，无需额外 SDK |
| Anthropic | `AGENTOS_MODEL=anthropic`，安装 `anthropic` 包并提供 `ANTHROPIC_API_KEY`，用 `AGENTOS_MODEL_ID` 指定可用模型 | 可选在线后端，按任务审批。SDK 内部自动重试已关闭 |

两个在线后端都可能产生费用。**密钥验证**确认服务是否接受凭证，**外发审批**确认用户是否同意发送这一份资料。复用凭证不会自动批准下一份文档。

### DeepSeek 桌面操作

```powershell
$env:AGENTOS_MODEL = "deepseek"
.\.venv\Scripts\python.exe -m agentos gui
```

1. **本地读取。** 点击“添加资料”→“处理队列”。先解析并分块，读取失败无需输入 Key。
2. **逐份审批。** 弹窗显示文档、模型、分块数、预计剩余调用和可用预算。选择“批准并继续”“改用本地”“拒绝”或“稍后处理”。多份资料依次弹窗，其他可运行任务继续处理。
3. **首次验证。** 点“批准并继续”后，程序优先使用已设置的 `DEEPSEEK_API_KEY`，否则弹出掩码输入框。输入后点“验证并继续”或按 Enter，按 Esc 可取消。验证在后台完成，验证请求不含文档正文。取消或验证失败时任务仍待审批。
4. **自动续跑。** 验证通过后无需再点“处理队列”。同一 GUI 会话可复用已验证的密钥。转本地、补足预算或解决报告冲突后也会继续调度就绪任务。输入密钥和追加预算的弹窗会按控件尺寸留出底部按钮区。
5. **稍后再处理。** 关闭弹窗或点“稍后处理”会保留任务，同一审批在当前会话内不重复弹出。双击高亮任务行，或选中后点“操作明细与审批”重新打开。重启后打开同一数据库即可找回待审批任务；模型不匹配时请切回原模型或改用本地。

窗口底部可查看验证状态和“清除会话密钥”。清除后本次窗口下次需要重新输入，不会删除系统环境变量或撤回已发出的请求。手动输入的密钥仅在会话及对应请求中使用，不写入数据库、日志、配置文件或报告。关闭 GUI 后要重新验证。若在线调用明确返回 401 或 403，GUI 会清掉当前凭证并重新等待审批。

### DeepSeek 命令行操作

CLI 的 `run` 和 `watch` 在启动调度前先验证 Key。未设环境密钥时，每次启动这些命令都需要隐藏输入。以下示例中的路径、任务号和审批号请按实际情况替换。若同一内容已在库中，先用 `status` 检查现有任务。

```powershell
$env:AGENTOS_MODEL = "deepseek"
.\.venv\Scripts\python.exe -m agentos submit "E:\课程资料\lecture.pdf"
.\.venv\Scripts\python.exe -m agentos run
.\.venv\Scripts\python.exe -m agentos status
.\.venv\Scripts\python.exe -m agentos ops 1
```

例如 `status` 显示 `approve 1 3`，其中 `1` 是任务号，`3` 是本次审批操作号。**核对文件、模型和费用后**，若同意外发才执行下面两行。过期审批号会被拒绝。CLI 决定后，若没有正在运行的调度器，需再执行 `run`。

```powershell
.\.venv\Scripts\python.exe -m agentos approve 1 3
.\.venv\Scripts\python.exe -m agentos run
```

若决定转本地，可用下面的命令替代批准操作。最后两行会以 Local 处理当前库中所有就绪任务，适用于没有其他待运行在线任务的情况。

```powershell
.\.venv\Scripts\python.exe -m agentos local 1
$env:AGENTOS_MODEL = "local"
.\.venv\Scripts\python.exe -m agentos run
```

## 五大模块

下面从操作系统课程的角度解释执行过程。项目运行在单机上，只有一个 Agent，同一数据库同时只有一个活跃调度器。模型可以并发调用。进程、管道、线程与文件锁由宿主操作系统提供，任务管理和调度策略在应用层实现。

### 一、进程与任务管理

**任务、分块、操作是三个粒度。** 任务记录承担类似进程控制块（PCB）的职责。任务号标识一份资料，块号标识其中一段文本，操作号标识一次具体尝试。界面的块号从 1 开始，数据库里的 `idx` 从 0 开始。

| SQLite 表 | 记录什么 | 用来回答什么 |
| --- | --- | --- |
| `tasks` | 文档哈希、阶段、状态、队列位置、重试时刻、预算、授权、报告路径 | 这份资料现在能否运行？ |
| `chunks` | 文本、摘要和复习题，以任务号和块号定位 | 哪一块还缺哪一种结果？ |
| `operations` | 每次读取、分块、模型尝试、审批、追加预算和报告发布的编号、状态、起止时间及相关元数据 | 哪次超时了？耗时多少？哪些操作未决？ |
| `checkpoints` | 已完成的提取、分块结果和最终报告等恢复位置 | 重启后哪些工作已经提交？ |
| `events` | 任务领取、阻塞、唤醒、重试、失败和用户决定等事件 | 多个任务按什么顺序推进？ |

**阶段决定下一步做什么。** `extract → summarize → questions → write → done`。按默认 600 字符切块，优先保留句子，超长句再切开。文本块与 PDF 页码没有一一对应关系。

**状态决定当前能否调度。** 例如，任务可以同时处于 `summarize` 阶段和 `budget_wait` 状态，表示还有摘要未完成，但必须先补预算。

| 状态 | 为什么停在这里 | 谁来推进 |
| --- | --- | --- |
| `queued` / `running` | 就绪 / 已被领取 | 调度器 |
| `blocked` | 等待一个已派发的模型请求 | 工作线程发出完成通知 |
| `retry_wait` | 本轮尝试已耗尽 | 重试到期后调度器唤醒 |
| `approval` | 需要授权外发或重新验证密钥 | 批准、转本地或拒绝 |
| `budget_wait` | 执行时间、次数或 Token 预算不足 | 用户追加对应额度 |
| `uncertain` | 在线调用可能已执行，结果无法确认 | 核对服务记录后决定重发、转本地或拒绝 |
| `verify` | 目标报告存在且内容不同 | 用户另存、授权覆盖或拒绝 |
| `done` / `failed` / `rejected` | 完成 / 失败 / 人工拒绝 | 已结束，查看报告或具体原因 |

### 二、调度与并发管理

调度器以 `queue_order` 和任务号选择就绪任务。**协作式轮转（RR）的单位是一次分块请求**，每次领取最多派发一次摘要或出题。单次请求的时长由模型响应决定，没有固定毫秒数的抢占时钟。

假设长讲义 A 和短提纲 B 同时就绪，并发上限设为 2。下表是一种可能的顺序。

| 时刻 | A | B | 调度器 |
| --- | --- | --- | --- |
| 1 | 摘要请求已发出，阻塞 | 就绪 | 继续领取 B |
| 2 | 等待模型 | 摘要请求已发出，阻塞 | 名额用满，等待通知 |
| 3 | 仍在等待 | 摘要先返回，事务提交后回队尾 | 收回一个名额 |
| 4 | 仍在等待 | 被再次选中，开始出题 | B 可以先于 A 继续 |
| 5 | 摘要返回并回到队尾 | 等待出题结果 | 继续调度就绪任务 |

- 线程池和未结算请求计数共同限制并发。每个任务最多一个请求在途。等待审批、预算或重试期间不占模型名额。读文件、OCR 和报告发布仍同步执行，耗时较长时会延后其他派发。
- 本地失败会重新排队。本轮尝试耗尽后按指数退避进入 `retry_wait`，默认延迟约 2、4、8 秒。普通 `run` 等待到期重试，只剩人工决定时返回并释放锁。
- `run --limit 2` 最多领取两次任务，退出前收齐已发出的请求。`watch` 每轮最多领取并发上限次，不原地等待未来的重试时刻。

### 三、进程通信与同步

| 参与者 | 使用的机制 | 保护的边界 |
| --- | --- | --- |
| 模型子进程与工作线程 | 每次尝试用 `spawn` 创建子进程，以单向 Pipe 传回文本、用量或错误 | 超时可终止并回收本地子进程 |
| 工作线程与调度线程 | Future 完成后进入通知队列，由调度器按操作号结算 | 模型工作线程不直接写 SQLite |
| GUI 与后台调度 | 后台发送完成或错误事件，Tk 主线程处理消息并定时刷新，各自使用独立数据库连接 | 等待模型或验证密钥时界面仍可操作 |
| GUI、CLI、watch | 以数据库真实路径对应的 `*.scheduler.lock` 互斥，Windows 使用 `msvcrt`，Linux/macOS 使用 `flock` | 同一时刻只允许一个调度器恢复和处理同一数据库 |
| 领取任务与人工决定 | SQLite 写事务、审批操作号复核 | 避免重复领取或旧弹窗批准已改变的操作 |

先取得进程锁，再恢复遗留的 `running` 和 `blocked` 任务。否则第二个窗口可能把仍在工作的任务误判为崩溃遗留任务。进程退出后系统释放锁，磁盘上有锁文件并不说明锁仍被占用。其他窗口仍可查询进度。

### 四、存储与故障恢复

**一次模型请求有两个关键提交点。** 派发前提交操作意图、次数扣减和 `blocked` 状态。成功返回后，在同一个 SQLite 事务里提交摘要或复习题、操作结算、用量、成功事件、完成检查点和队尾位置。

- **结果提交前中断。** 已派发次数仍保留，未提交的结果和成功记录一起回滚。本地任务重做缺失块。在线调用可能已经计费，进入 `uncertain`，不会自动重发。
- **结果提交后中断。** 已保存的结果可以复用，重启后从下一处缺失结果继续。检查点不能保证外部服务只执行一次。

**报告发布还涉及文件系统。** 先在 `operations` 登记 `publish` 目标和预期 SHA-256，写入同目录临时文件并执行 `fsync`。新文件通过硬链接原子创建，已批准的覆盖通过 `os.replace` 原子替换。工作目录需支持硬链接，例如本机 NTFS。最后在事务中登记路径、操作结算、完成检查点、事件和任务终态。

| 重启核验时看到的情况 | 处理结果 |
| --- | --- |
| 未决报告缺失 | 用已保存的块补写，无需再次调用模型 |
| 报告内容与预期一致 | 只补数据库登记，原文件和修改时间保持不变 |
| 报告内容不同，例如用户增加了批注 | 停在 `verify`，可保留旧文件并另存、批准覆盖或拒绝 |
| 批准后版本再次变化 | 发布前再次比较，若发现新的不一致版本则重新核验 |
| 发布计划中的目录或预期内容已变化 | 停止并报错，先核对工作目录及任务版本 |

以上核验针对**未完成的发布**。已经标记 `done` 的报告后来被手动删除，不会因再次执行 `run` 就自动重建。

### 五、资源与权限管理

**授权范围。** 读取时核对所提交文件的 SHA-256，提取前后都检查版本。在线外发授权绑定任务、文档哈希、模型服务和模型 ID。更换在线模型需重新审批。“改用本地”保留已保存的结果，剩余请求固定走 Local。报告只发布在工作目录内，拒绝链接目标、已登记的输入路径、任务库和锁文件。覆盖授权还要匹配目标路径、预期内容和用户核验过的冲突版本。

**配置生效时间。** 次数、秒数和 Token 三项任务预算在提交时写入 SQLite，重启不会清零。修改环境变量只影响之后提交的新任务，已有任务用 `budget` 追加。其他运行参数在启动程序时读取。

| 环境变量 | 默认值 | 作用 |
| --- | ---: | --- |
| `AGENTOS_CALL_LIMIT` | 100 | 每个新任务的模型尝试次数，派发即扣，失败和重试也计入 |
| `AGENTOS_TIME_LIMIT` | 600 | 每个新任务的累计执行秒数 |
| `AGENTOS_TOKEN_LIMIT` | 200000 | 每个新任务在线输入和输出的合计额度 |
| `AGENTOS_CONCURRENCY` | 3 | 每个调度器允许的同时在途模型请求数 |
| `AGENTOS_CHUNK_SIZE` | 600 | 切块目标上限，按字符计 |
| `AGENTOS_TIMEOUT` | 20 | 单次模型调用超时秒数，实际取此值与剩余执行秒数的较小值 |
| `AGENTOS_RETRIES` | 3 | 本地每轮尝试上限，包含首次尝试 |
| `AGENTOS_TASK_RETRIES` | 3 | 任务级延迟重试轮数上限 |
| `AGENTOS_RETRY_BACKOFF` / `AGENTOS_RETRY_MAX_BACKOFF` | 2 / 60 | 重试初始延迟与最大延迟，单位秒 |

- **时间**累计读取、分块、模型尝试和发布耗时，不计就绪排队、退避和人工等待。读取、OCR 和发布不受任务时间预算的强制中断。恢复时遗留的模型请求按派发时的超时上限记账。
- **Token**在派发前按“提示词与文本的 UTF-8 字节数 + 64 + 1024”预留，1024 是单次输出上限。正常返回时优先使用服务商的 `usage`，未知用量按预留值保守结算。GUI 中明确被拒绝的 DeepSeek 凭证记为 `denied`，该次不扣在线 Token。Local 只使用次数与时间。实际费用以服务商账单为准。
- **预算暂停**发生在下一次请求无法派发时。若所有分块结果已齐，即使调用次数用尽也能发布报告。GUI 追加框按“次数 秒数 Token”输入，例如 `1 0 0` 表示只加一次调用。三项均为非负整数，至少一项大于零。

本项目面向受信任的单机用户。审批控制应用内的外发和覆盖行为，不能替代操作系统文件权限或多用户身份管理。多 Agent 通信、分布式调度、向量记忆和内核级抢占不在当前范围内。

## 命令速查

以下各行是独立示例，统一在命令前加 `.\.venv\Scripts\python.exe -m agentos `。文件路径、任务号和操作号按实际替换。先用 `status` 看任务状态，再用 `ops` 看具体原因。

| 子命令 | 作用与注意事项 |
| --- | --- |
| `submit "A.pdf" "B.txt"` | 手动提交一份或多份资料，内容哈希相同则复用已有任务 |
| `watch "E:\收件箱" --interval 2` | 轮询目录第一层，PDF、TXT、MD 的大小与修改时间连续两次相同才提交，自动调度，Ctrl+C 停止。收件目录和报告目录请分开 |
| `run` / `run --limit 1` | 处理就绪队列 / 最多领取一次任务 |
| `status` | 列出阶段、状态、进度、额度、重试时间及可选操作 |
| `logs 1 --limit 50` | 最近 50 条任务事件。省略任务号可查看跨任务顺序 |
| `ops 1` | 按操作号查看起止时间、耗时、块号、模型、用量和失败原因 |
| `show 1` | 在终端输出已生成的报告 |
| `approve 1 3` | 核对后批准本次外发或确认重发，第二个数字是审批操作号 |
| `local 1` | 在 `approval` 或 `uncertain` 时把剩余部分转为本地 |
| `reject 1` | 拒绝外发、重发或报告覆盖决定，任务结束为 `rejected` |
| `budget 1 --calls 20 --seconds 120 --tokens 20000` | 追加预算，可只写一项。不能代替外发或覆盖授权 |
| `save-as 1` | 当 `verify` 时保留原件，另存为带核验号的报告 |
| `overwrite 1 8` | 仅同意覆盖任务 1 的核验操作 8 对应的版本 |
| `delete 1` | 删除任务、块、检查点、事件和操作记录。保留源文件及报告。`running` 和 `blocked` 不允许删除 |
| `gui` / `demo` | 打开桌面窗口 / 运行内置的离线故障演示 |

## 故障排查

| 现象 | 先检查什么 |
| --- | --- |
| `read failed`，模型尝试为 0 | 失败发生在读取阶段。核对文件、虚拟环境、PyMuPDF 和 OCR 诊断。模型尚未处理正文 |
| `Get-Command tesseract` 失败 | 先用完整路径执行 `--list-langs`，再检查 `_find_tesseract()`。自选目录未被定位时再设置 PATH |
| 重复提交后仍是 `failed` | 内容哈希去重保留旧状态。修复原因后，仅在确认无需保留历史时删除该失败任务并重新提交 |
| 队列结束但没有报告 | 查看 `status` 和 `ops`。审批、预算不足、在线结果未知和报告冲突都可能需要决定，无需重提文件 |
| 外发后超时或重启提示 `uncertain` | 终止本地进程无法撤回远端请求。先核对供应商用量，再决定重发、转本地或拒绝，重发可能重复计费 |
| GUI 与终端看到不同任务 | 核对两端使用的解释器、数据库和工作目录。新终端不会继承另一个终端的临时设置 |
| 已有调度器运行 | 在另一端查看 `status`，等当前调度结束。不要靠删除锁文件强行接管 |

## 测试与演示

```powershell
.\.venv\Scripts\python.exe -m unittest discover -v
```

本轮共 38 个测试用例，覆盖任务删除与超时隔离、PDF 提取与 Tesseract 定位、调度与故障恢复、GUI 审批与密钥流程。GUI 测试包含取消、旧审批失效、同一会话复用密钥和 100% 至 200% Tk 缩放下的输入框布局。没有 Tk 图形环境时 GUI 用例会跳过。在线服务用离线替身模拟，真实 API 和扫描件质量需另行验证。

**课堂演示**可以在独立测试库中进行。提交两份单块资料前先设 `$env:AGENTOS_CALL_LIMIT = "1"`。运行后两个任务都只完成摘要。只给任务 1 追加一次，观察它生成报告，而任务 2 仍停在 `budget_wait`。完整命令和 GUI 步骤见 [test.md](test.md)。

`demo` 固定用 Local，会重建项目里的 `.demo/`，请勿将个人文件放在其中。演示会在第 5 次结果提交后强制退出调度进程，再检查恢复、去重和坏文件隔离。统计中的“多余成功提交次数”按已提交成功事件计算，不能用来推断远端重复计费次数。

<details>
<summary>故障注入和代码入口</summary>

故障注入只用于隔离数据库和独立报告目录。完成后清除相应环境变量，避免影响正常队列。

| 变量 | 验证内容 |
| --- | --- |
| `AGENTOS_INJECT_SLOW` | Local 每次调用额外等待的秒数 |
| `AGENTOS_INJECT_FAILURES` | 当前运行时前 N 次尝试注入故障 |
| `AGENTOS_CRASH_BEFORE_CHUNK_COMMIT` | 第 N 次成功返回后、结果提交前退出，退出码 91 |
| `AGENTOS_CRASH_AFTER_CALLS` | 第 N 次结果提交后退出，退出码 91 |
| `AGENTOS_CRASH_AFTER_PUBLISH=1` | 报告发布或核验后、完成登记前退出，退出码 92 |

| 从哪里读代码 | 负责什么 |
| --- | --- |
| [cli.py](agentos/cli.py) · [gui.py](agentos/gui.py) · [reviews.py](agentos/reviews.py) · [views.py](agentos/views.py) | 用户入口、任务列表、决策弹窗、操作明细 |
| [scheduler.py](agentos/scheduler.py) · [runtime.py](agentos/runtime.py) | 进程锁、就绪队列、派发、唤醒与阶段推进 |
| [store.py](agentos/store.py) · [reports.py](agentos/reports.py) | SQLite 事务、旧库迁移、授权、用量和报告核验 |
| [pdf.py](agentos/pdf.py) · [model.py](agentos/model.py) · [tools.py](agentos/tools.py) | 文字提取、OCR、模型会话、隔离子进程和超时 |
| [config.py](agentos/config.py) · [demo.py](agentos/demo.py) · [tests/](tests/) | 配置、故障演示与自动化回归 |

</details>
