# 测试用例与演示方法

本文用于在 Windows PowerShell 中手工验证当前 AgentOS。示例使用离线 `LocalModel`，不需要 API 密钥。测试数据库和报告放在系统临时目录，不会覆盖项目默认的 `agentos.db` 和 `workspace/`。

## 准备环境

打开 PowerShell，进入项目目录并创建本轮专用测试目录：

```powershell
cd "E:\大三上\操作系统设计与实现\AgentOS-fork"

$runId = Get-Date -Format "yyyyMMdd-HHmmss"
$testRoot = Join-Path $env:TEMP "agentos-test-$runId"
New-Item -ItemType Directory -Force -Path $testRoot | Out-Null
Write-Host "本轮测试目录：$testRoot"

$env:AGENTOS_MODEL = "local"
$env:AGENTOS_DB = Join-Path $testRoot "tasks.db"
$env:AGENTOS_WORK = Join-Path $testRoot "reports"

Remove-Item Env:AGENTOS_INJECT_FAILURES -ErrorAction SilentlyContinue
Remove-Item Env:AGENTOS_INJECT_SLOW -ErrorAction SilentlyContinue
Remove-Item Env:AGENTOS_CRASH_AFTER_CALLS -ErrorAction SilentlyContinue
Remove-Item Env:AGENTOS_TIMEOUT -ErrorAction SilentlyContinue
Remove-Item Env:AGENTOS_RETRIES -ErrorAction SilentlyContinue
Remove-Item Env:AGENTOS_TASK_RETRIES -ErrorAction SilentlyContinue

Set-Content (Join-Path $testRoot "lecture-a.md") `
  "A CPU scheduler selects a ready process. FIFO scheduling runs tasks in arrival order." -Encoding utf8
Set-Content (Join-Path $testRoot "lecture-b.txt") `
  "Virtual memory maps virtual pages to physical frames. A page fault loads a missing page." -Encoding utf8
Copy-Item (Join-Path $testRoot "lecture-a.md") (Join-Path $testRoot "lecture-a-copy.md")
```

每个场景使用单独的数据库文件。每个场景在同一测试目录中建议只跑一次；想从头重跑全部场景时，重新执行准备步骤生成新的目录。

## 自动化回归测试

运行仓库内的标准库测试：

```powershell
py -m unittest discover -v
```

当前测试覆盖模型调用成功、从 GUI 风格后台线程启动隔离进程、超时进程不会迟到写入、删除任务及相关记录，以及运行中任务不能删除。

## 提交、去重和 FIFO

在准备好的 PowerShell 窗口中运行：

```powershell
$env:AGENTOS_DB = Join-Path $testRoot "queue.db"
$env:AGENTOS_WORK = Join-Path $testRoot "queue-reports"

py -m agentos submit `
  (Join-Path $testRoot "lecture-a.md") `
  (Join-Path $testRoot "lecture-b.txt") `
  (Join-Path $testRoot "lecture-a-copy.md")
py -m agentos status
py -m agentos run
py -m agentos status
py -m agentos logs
py -m agentos show 1
```

预期两个不同内容的资料入队，内容相同的副本被哈希去重。运行后两个任务均完成，报告和分块进度出现在状态中。日志中的任务开始顺序应符合入队顺序。

## GUI

先给 GUI 指定独立数据库和报告目录，再独立启动窗口：

```powershell
$env:AGENTOS_DB = Join-Path $testRoot "gui.db"
$env:AGENTOS_WORK = Join-Path $testRoot "gui-reports"
Start-Process -FilePath py `
  -ArgumentList @('-m', 'agentos', 'gui') `
  -WorkingDirectory (Get-Location)
```

在窗口中依次操作：

1. 点击“添加资料”，选择 `lecture-a.md`、`lecture-b.txt` 和 `lecture-a-copy.md`。
2. 确认列表显示两个新任务，重复内容已跳过。
3. 点击“处理队列”，确认状态、摘要/复习题进度会自动刷新。
4. 选择任务，检查下方日志和错误信息。
5. 双击已完成任务，或选择后点击“查看报告”。
6. 选择失败或已完成任务，点击“删除任务”并确认。该任务从列表消失。任务记录、分块、检查点和日志被删除，已生成的报告文件保留。

运行 GUI 的 PowerShell 会立即返回提示符，可以继续执行 `py -m agentos status` 或 `py -m agentos logs`。GUI 和 CLI 必须使用相同的 `AGENTOS_DB` 才会查看同一批任务。

## 目录监视

目录监视窗口会持续运行。打开第一个 PowerShell 窗口并启动监视：

```powershell
$watchRoot = Join-Path $testRoot "watch"
$watchInbox = Join-Path $watchRoot "inbox"
New-Item -ItemType Directory -Force -Path $watchInbox | Out-Null
$env:AGENTOS_DB = Join-Path $watchRoot "watch.db"
$env:AGENTOS_WORK = Join-Path $watchRoot "reports"

py -m agentos watch $watchInbox --interval 1
```

在第二个 PowerShell 窗口中设置同样的数据库和报告路径，再复制资料到监视目录：

```powershell
$testRoot = Read-Host "输入准备步骤打印的测试目录完整路径"
$watchRoot = Join-Path $testRoot "watch"
$watchInbox = Join-Path $watchRoot "inbox"
$env:AGENTOS_MODEL = "local"
$env:AGENTOS_DB = Join-Path $watchRoot "watch.db"
$env:AGENTOS_WORK = Join-Path $watchRoot "reports"

Copy-Item (Join-Path $testRoot "lecture-b.txt") $watchInbox
```

预期监视窗口在文件稳定后报告任务入队并自动完成。再复制一份内容相同、文件名不同的资料，应显示去重。回到监视窗口按 Ctrl+C 停止。

## 延迟重试

切回准备好的 PowerShell，使用独立数据库并注入前三次模型调用失败：

```powershell
$env:AGENTOS_DB = Join-Path $testRoot "retry.db"
$env:AGENTOS_WORK = Join-Path $testRoot "retry-reports"
$env:AGENTOS_RETRIES = "3"
$env:AGENTOS_TASK_RETRIES = "1"
$env:AGENTOS_RETRY_BACKOFF = "1"
$env:AGENTOS_RETRY_MAX_BACKOFF = "1"
$env:AGENTOS_INJECT_FAILURES = "3"

py -m agentos submit (Join-Path $testRoot "lecture-a.md")
py -m agentos run
py -m agentos status
py -m agentos logs 1
```

预期第一次模型调用的三次内部尝试失败，任务进入 `retry_wait`。等待约一秒后任务重新排队并完成。日志应记录失败、等待重试和后续成功。

## 超时隔离

设置一个五秒慢模型和一秒超时：

```powershell
$env:AGENTOS_DB = Join-Path $testRoot "timeout.db"
$env:AGENTOS_WORK = Join-Path $testRoot "timeout-reports"
$env:AGENTOS_TIMEOUT = "1"
$env:AGENTOS_RETRIES = "1"
$env:AGENTOS_TASK_RETRIES = "0"
$env:AGENTOS_INJECT_SLOW = "5"
Remove-Item Env:AGENTOS_INJECT_FAILURES -ErrorAction SilentlyContinue

py -m agentos submit (Join-Path $testRoot "lecture-a.md")
Measure-Command { py -m agentos run } | Select-Object TotalSeconds
py -m agentos status
```

预期运行约一秒多就返回，任务变为 `failed`，错误记录说明超时的隔离进程已终止。不会等待模型完整睡眠五秒。

## 文件变化和失败隔离

提交后修改文件，验证输入版本检查：

```powershell
$env:AGENTOS_DB = Join-Path $testRoot "changed-file.db"
$env:AGENTOS_WORK = Join-Path $testRoot "changed-file-reports"
$mutationFile = Join-Path $testRoot "mutation.md"
Set-Content $mutationFile "Original document version." -Encoding utf8
py -m agentos submit $mutationFile
Set-Content $mutationFile "Changed after submission." -Encoding utf8
py -m agentos run
py -m agentos status
```

预期任务失败，错误指出文件在提交后发生变化。重新生成原测试资料后，用无效 PDF 和有效文本验证失败隔离：

```powershell
Set-Content (Join-Path $testRoot "broken.pdf") "This is not a PDF file." -Encoding ascii
Set-Content (Join-Path $testRoot "valid.txt") "A scheduler selects a ready process." -Encoding utf8
$env:AGENTOS_DB = Join-Path $testRoot "failure-isolation.db"
$env:AGENTOS_WORK = Join-Path $testRoot "failure-isolation-reports"
$env:AGENTOS_TIMEOUT = "20"
$env:AGENTOS_RETRIES = "3"
$env:AGENTOS_TASK_RETRIES = "3"
Remove-Item Env:AGENTOS_INJECT_SLOW -ErrorAction SilentlyContinue
Remove-Item Env:AGENTOS_INJECT_FAILURES -ErrorAction SilentlyContinue
py -m agentos submit `
  (Join-Path $testRoot "broken.pdf") `
  (Join-Path $testRoot "valid.txt")
py -m agentos run
py -m agentos status
```

预期无效 PDF 失败，后续有效文本仍完成。

## 任务删除

删除命令只接受任务编号，不能删除运行中的任务：

```powershell
$env:AGENTOS_DB = Join-Path $testRoot "failure-isolation.db"
$env:AGENTOS_WORK = Join-Path $testRoot "failure-isolation-reports"
py -m agentos status
py -m agentos delete 1
py -m agentos status
py -m agentos submit (Join-Path $testRoot "broken.pdf")
```

预期原失败任务记录消失，同一文件可以再次提交。删除完成任务时，数据库记录会删除，已生成的报告文件会保留。

验证报告文件保留时，可在删除一个已完成任务后用 `Test-Path` 检查它原来的报告路径，例如 `Test-Path (Join-Path $testRoot "failure-isolation-reports\002_report.md")`。

## 中断恢复

此项通过实际停止正在运行的进程验证。先创建较长文本和独立数据库：

```powershell
$longLines = 1..80 | ForEach-Object {
  "Section $_. The scheduler selects a ready process and preserves FIFO order."
}
Set-Content (Join-Path $testRoot "long-lecture.txt") ($longLines -join "`n") -Encoding utf8
$env:AGENTOS_DB = Join-Path $testRoot "recovery.db"
$env:AGENTOS_WORK = Join-Path $testRoot "recovery-reports"
$env:AGENTOS_TIMEOUT = "15"
$env:AGENTOS_RETRIES = "1"
$env:AGENTOS_TASK_RETRIES = "0"
$env:AGENTOS_INJECT_SLOW = "2"
py -m agentos submit (Join-Path $testRoot "long-lecture.txt")
py -m agentos run
```

在第二个 PowerShell 窗口先输入准备步骤打印的测试目录完整路径，再设置相同的 `AGENTOS_DB` 和 `AGENTOS_WORK`。反复运行 `py -m agentos status`。看到摘要进度至少达到 `1/N`、任务仍在运行时，回到运行窗口按 Ctrl+C。然后在第二个窗口关闭慢调用注入并继续：

```powershell
$testRoot = Read-Host "输入准备步骤打印的测试目录完整路径"
$env:AGENTOS_MODEL = "local"
$env:AGENTOS_DB = Join-Path $testRoot "recovery.db"
$env:AGENTOS_WORK = Join-Path $testRoot "recovery-reports"
$env:AGENTOS_INJECT_SLOW = "0"
py -m agentos run
py -m agentos status
py -m agentos logs 1
```

预期调度器将遗留的 `running` 任务恢复，并从已保存的分块结果继续。若中断发生在某块模型调用完成并保存之前，该块会重新调用，这是检查点的预期边界。

`py -m agentos demo` 也包含故障演示，但其中强制终止进程的 `SIGKILL` 路径在 Windows 上可能表现不同。跨平台手工验证恢复时优先使用上述 Ctrl+C 流程。
