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
Remove-Item Env:AGENTOS_CRASH_BEFORE_CHUNK_COMMIT -ErrorAction SilentlyContinue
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

## 提交、去重和分块轮转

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

预期两个不同内容的资料入队，内容相同的副本被哈希去重。运行后两个任务均完成，报告和分块进度出现在状态中。队列初始按入队顺序选择任务。长文档处理期间，每完成一个摘要块或复习题块就回到队尾，因此其他就绪任务会在它完成前获得时间片。`run --limit 1` 可用于观察单个时间片后的状态。

## 调度器进程锁

用同一个数据库启动一个长时间运行的调度器，再从第二个 PowerShell 窗口尝试启动另一个调度器：

```powershell
$env:AGENTOS_DB = Join-Path $testRoot "lock.db"
$env:AGENTOS_WORK = Join-Path $testRoot "lock-reports"
$env:AGENTOS_INJECT_SLOW = "3"
$env:AGENTOS_TIMEOUT = "10"
py -m agentos submit (Join-Path $testRoot "lecture-a.md")
py -m agentos run
```

第一个窗口运行期间，在第二个窗口设置相同的 `AGENTOS_DB`，然后运行 `py -m agentos run`。预期第二个调度器提示该数据库已有调度器运行并退出，不会执行启动恢复。第一个调度器结束后，再运行一次命令应可正常取得锁并调度。锁文件 `lock.db.scheduler.lock` 可以保留在磁盘，锁的占用由操作系统管理，进程结束后自动释放。

用故障注入可重复检查事务提交前后的一致性。先让第一个模型调用成功后、结果事务提交前杀死调度器：

```powershell
$env:AGENTOS_DB = Join-Path $testRoot "atomic-before.db"
$env:AGENTOS_WORK = Join-Path $testRoot "atomic-before-reports"
$env:AGENTOS_CRASH_BEFORE_CHUNK_COMMIT = "1"
py -m agentos submit (Join-Path $testRoot "lecture-a.md")
py -m agentos run
py -m agentos status
py -m agentos logs 1
```

预期进程被终止，派发和阻塞记录存在，模型调用成功事件、分块结果、完成检查点和唤醒事件均未提交。清除注入变量后重启，当前块会重新调用并正常保存：

```powershell
Remove-Item Env:AGENTOS_CRASH_BEFORE_CHUNK_COMMIT
py -m agentos run
```

提交后崩溃使用另一份干净数据库验证：

```powershell
$env:AGENTOS_DB = Join-Path $testRoot "atomic-after.db"
$env:AGENTOS_WORK = Join-Path $testRoot "atomic-after-reports"
$env:AGENTOS_CRASH_AFTER_CALLS = "1"
py -m agentos submit (Join-Path $testRoot "lecture-a.md")
py -m agentos run
py -m agentos status
py -m agentos logs 1
```

预期首个分块的结果、完成检查点、完成事件和队列状态已经一并提交，随后进程被终止。清除 `AGENTOS_CRASH_AFTER_CALLS` 并重启后，该块不会重做。两种边界都不会出现完成检查点存在但摘要或复习题为空的状态。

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

## DeepSeek API 与 PDF OCR

先确保已安装 DeepSeek API Key 可用，并按 README 安装 PyMuPDF、Tesseract 及 `chi_sim`、`eng` 语言数据。检查语言包：

```powershell
tesseract --list-langs
```

在隔离数据库中用 DeepSeek 和 OCR 处理这份 PDF：

```powershell
$env:AGENTOS_MODEL = "deepseek"
$env:AGENTOS_DB = Join-Path $testRoot "deepseek.db"
$env:AGENTOS_WORK = Join-Path $testRoot "deepseek-reports"
py -m agentos status
py -m agentos submit "E:/大三上/嵌入式系统概论/Lectures/Fall_Detection_projects_vscode_wokwi实验过程参考 (1).pdf"
py -m agentos run
py -m agentos status
py -m agentos logs 1
```

CLI 会隐藏输入 DeepSeek API Key，并先验证 Key。通过后，程序在本地解析 PDF，必要时用 Tesseract OCR，然后暂停在 approval。核对 `py -m agentos ops 1`，此时模型尝试为 0。只有同意费用和发送内容时才按 status 给出的审批号执行 `py -m agentos approve 1 3`（3 换成实际值），再运行 `py -m agentos run`。也可用 `py -m agentos local 1` 转本地。原始 PDF 不会上传。API 调用需要联网并可能产生费用。若 OCR 质量差，检查报告中的原文识别结果并调整扫描分辨率或 Tesseract 语言包。若任务仍在 extract 阶段失败，API 尚未处理文档，可查看完整错误中的 OCR 诊断。

如果要在原来已有失败任务的数据库里重试，先对该数据库执行 `py -m agentos delete <旧失败任务编号>`，再重新 `submit` 文件。相同内容哈希的失败记录会被视为重复任务，不会自动重建。

### GUI 自动审批与密钥复用

在已有测试目录中选择独立的数据库。以下自动化测试用真实 Tk 控件和本地模拟响应，不需要有效密钥。

```powershell
.\.venv\Scripts\python.exe -m unittest tests.test_reviews -v
```

手动验证可在项目目录执行以下命令。

```powershell
$env:AGENTOS_DB = Join-Path $testRoot "gui-review.db"
$env:AGENTOS_WORK = Join-Path $testRoot "gui-review-reports"
$env:AGENTOS_MODEL = "deepseek"
.\.venv\Scripts\python.exe -m agentos gui
```

1. 添加两份不同的短文本，点击“处理队列”。首次弹窗前无需输入 Key，检查文件、块数、预计次数和预算。
2. 对第一份点“稍后处理”，第二份点“改用本地”。第二份应自动继续。第一份仍高亮，双击可重新打开审批。
3. 若未配置环境密钥，点击“批准并继续”后取消输入。窗口应保留，模型尝试仍为零。选择“拒绝”可结束任务。
4. 仅在同意外发与计费时，用两份新文本分别批准并输入有效密钥。第二份仍需审批，但同一会话不再要求输入。清除会话密钥后，新审批应重新提示输入。
5. 若已有旧的待审批任务，使用相同数据库和在线模型重启 GUI，检查是否直接弹窗。无需删除或重新提交。
6. 验证结束后，继续离线测试前执行 `$env:AGENTOS_MODEL = "local"`。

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

预期调度器将遗留的本地 `running` 和 `blocked` 任务恢复，并从已保存的分块结果继续。若中断发生在某块模型调用完成并保存之前，该块会重新调用，这是检查点的预期边界。

内置演示 `py -m agentos demo` 固定使用 Local，会重建项目里的 `.demo` 临时目录。

## 五大模块的连贯演示

沿用开头的准备步骤。若使用虚拟环境，下面所有 `py` 均可换成 `.\.venv\Scripts\python.exe`。新一轮演示先清除前面设置的故障注入变量。

### 1．任务管理与操作明细

```powershell
$env:AGENTOS_MODEL = "local"
$env:AGENTOS_DB = Join-Path $testRoot "bounded.db"
$env:AGENTOS_WORK = Join-Path $testRoot "bounded-reports"
$env:AGENTOS_CALL_LIMIT = "1"
$env:AGENTOS_CONCURRENCY = "2"
$env:AGENTOS_INJECT_SLOW = "2"
py -m agentos submit (Join-Path $testRoot "lecture-a.md") (Join-Path $testRoot "lecture-b.txt")
py -m agentos status
```

两个任务都是 queued。额度在提交时确定。

### 2．调度与并发

```powershell
py -m agentos run
py -m agentos logs
py -m agentos ops 1
```

日志中，两次阻塞通常出现在首个返回之前。两个摘要各占一次额度，任务尝试出题时停在 budget_wait。再执行 run，未追加前不会反复重试。可用 GUI 查看“等待模型”和“预算不足”。

### 3．进程通信与同步

沿用上文进程锁和超时隔离用例。若想同时观察两个窗口，先启动 GUI，命令行执行 run。GUI 能刷新状态，重叠调度会提示锁冲突。测试 `test_block_wake_and_bound` 验证慢请求等待时快请求可以先完成，并发上限生效。

### 4．存储与未决发布核验

```powershell
Remove-Item Env:AGENTOS_CALL_LIMIT, Env:AGENTOS_INJECT_SLOW -ErrorAction SilentlyContinue
$env:AGENTOS_DB = Join-Path $testRoot "publish.db"
$env:AGENTOS_WORK = Join-Path $testRoot "publish-reports"
py -m agentos submit (Join-Path $testRoot "lecture-a.md")
$env:AGENTOS_CRASH_AFTER_PUBLISH = "1"
py -m agentos run
Remove-Item Env:AGENTOS_CRASH_AFTER_PUBLISH
$report = Join-Path $env:AGENTOS_WORK "001_report.md"
Add-Content $report "My handwritten note" -Encoding utf8
py -m agentos run
py -m agentos ops 1
py -m agentos save-as 1
py -m agentos run
Get-Content $report -Tail 2
py -m agentos status
```

首次运行预期以 92 退出。手动添加的文字会触发 verify。另存后，旧报告末尾仍有手写内容，任务指向另一份报告。换一套新目录重试，跳过 Add-Content 可验证仅补登记。覆盖分支见自动化测试 `test_changed_report_recheck_then_save_as`。

### 5．资源与权限

```powershell
$env:AGENTOS_DB = Join-Path $testRoot "bounded.db"
$env:AGENTOS_WORK = Join-Path $testRoot "bounded-reports"
py -m agentos budget 1 --calls 1
py -m agentos run
py -m agentos status
py -m agentos gui
```

任务 1 已完成，任务 2 仍暂停。在任务 2 的弹窗里选择“追加预算”，输入 `1 0 0` 后自动续跑。完成后核对两次模型操作和一次发布。离线验证外发审批、模型变更与未知结果可运行以下命令，测试替身不会联网。

```powershell
py -m unittest tests.test_system.SystemTests.test_budget_approval_and_model_change tests.test_system.SystemTests.test_uncertain_does_not_resend -v
```
