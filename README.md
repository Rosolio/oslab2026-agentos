# 面向课程资料整理的可恢复 AgentOS

操作系统设计与实现（2026 秋）期末大作业——第一版可运行实现。

用户提交 PDF、TXT 或 Markdown 课程资料后，系统自动完成 **提取文本 → 生成知识点摘要 → 生成复习题 → 保存报告**。
所有任务状态写入 SQLite；进程被强制关闭后重启，调度器会从最后一个成功检查点继续，
已完成的分块不会重复调用模型。

整个原型只依赖 Python 标准库，开箱即可运行。

## 快速开始

```bash
# 一键演示：崩溃恢复、内容去重、坏文件隔离、指标统计
python3 -m agentos demo

# 日常使用
python3 -m agentos submit 资料1.pdf 资料2.pdf   # 提交任务（按内容哈希去重）
python3 -m agentos run                           # 启动 FIFO 调度器，单执行槽位
python3 -m agentos status                        # 查看任务状态与分块进度
python3 -m agentos show 1                        # 在终端查看任务 1 的报告
python3 -m agentos delete 1                      # 删除任务记录
python3 -m agentos watch 资料目录                # 监视目录并自动提交稳定文件
python3 -m agentos gui                            # 打开桌面界面
python3 -m agentos logs [任务号]                 # 查看运行日志
```

Windows 也可以在 PowerShell 中使用 `py -m agentos ...`。若从 GUI 启动命令后还要继续在同一终端输入，可用 `Start-Process -FilePath py -ArgumentList @('-m', 'agentos', 'gui') -WorkingDirectory (Get-Location)` 独立启动窗口。

生成物默认位于 `agentos.db`（状态库）和 `workspace/`（Markdown 报告）。

> PDF 解析优先使用 pypdf 或系统 pdftotext，最后回退到内置轻量解析器。程序会过滤常见控制乱码、替代字符和私用字符。安装 pypdf 可改善中文 PDF 的文本映射。扫描件与加密 PDF 不在第一版范围内。

## 目录监视与报告查看

watch 命令每 2 秒扫描指定目录的第一层。文件大小和修改时间连续两次扫描未变化后才会入队，支持 PDF、TXT 和 Markdown。按 Ctrl+C 停止监视。目录监视采用轮询，不需要额外安装文件监听依赖。

show 命令直接在终端输出指定任务的报告。status 会显示任务阶段、已完成分块、模型调用失败次数、任务级重试轮次和报告路径。

gui 命令会打开 Tkinter 桌面界面，可选择资料、启动队列、查看任务进度、运行日志和生成报告，也可删除非运行中的任务记录。Tkinter 随 Python 提供，不需要额外安装 GUI 依赖。

GUI 任务列表自动刷新。选中任务后，下方显示该任务日志和失败原因。双击任务行或点击“查看报告”打开已生成报告。删除按钮仅删除非运行中任务的数据库记录和相关日志。

在 Windows PowerShell 中，若希望启动 GUI 后继续使用当前终端，可在项目目录运行：

~~~powershell
Start-Process -FilePath py -ArgumentList @('-m', 'agentos', 'gui') -WorkingDirectory (Get-Location)
~~~

delete 命令和 GUI 删除按钮会删除任务状态、分块、检查点和运行日志。运行中的任务不能删除，已生成的报告文件会保留。

~~~bash
python3 -m agentos watch 资料目录 --interval 2
python3 -m agentos show 2
~~~
## 模块划分

| 模块 | 文件 | 职责 |
| --- | --- | --- |
| 任务接口 | agentos/cli.py | 提交资料、监视目录、查看状态/日志/报告、启动调度 |
| 调度器 | `agentos/scheduler.py` | SQLite 持久化 FIFO 队列，启动时回收未完成任务 |
| 运行时 | `agentos/runtime.py` | 驱动 `extract → summarize → questions → write → done` 状态机 |
| 状态库 | `agentos/store.py` | 任务、分块、检查点、运行日志（SQLite） |
| 工具层 | `agentos/tools.py` | 文档读取、模型调用（超时/重试）、报告原子写入 |
| PDF 解析 | `agentos/pdf.py` | 内置解析 / pypdf / pdftotext 多级回退 |
| 模型接口 | `agentos/model.py` | `complete(system, user)` 统一接口 |

### 数据模型

- tasks：任务路径、标题、内容哈希、状态、阶段、FIFO 顺序、模型失败次数、任务重试轮次、重试时间、错误和报告路径。
- `chunks`：文本分块及其 `summary` / `questions`。分块级结果就是恢复检查点的最小粒度。
- `checkpoints`：阶段与分块进度快照。
- `events`：完整运行日志，`kind='model_call'` 用于统计模型调用次数。

## 故障恢复设计

| 异常情况 | 处理方式 |
| --- | --- |
| 程序被强制关闭 | 重启时把 `running` 任务退回队列，从 `stage` + 分块结果继续 |
| 模型调用超时或暂时失败 | 每次模型调用运行在可终止的隔离进程中；超时会终止并回收该进程。单次调用重试耗尽后进入 retry_wait，按退避时间重新加入 FIFO 队尾；最多进行 3 轮任务重试 |
| 文件重复提交 | SHA-256 内容哈希唯一约束，直接复用已有任务 |
| 文件在提交后变化 | 解析前后重新校验 SHA-256，版本不一致时停止任务并提示重新提交 |
| 文件损坏 | 该任务进入 `failed`，记录原因，后续任务继续执行 |
| 结果写入崩溃 | 先写同目录临时文件并 `fsync`，再 `os.replace` 原子替换 |
| 任务失败阻塞 | 永久失败任务和等待重试任务不会阻挡其他就绪任务 |

任务级重试次数和等待时间可通过 AGENTOS_TASK_RETRIES、AGENTOS_RETRY_BACKOFF、AGENTOS_RETRY_MAX_BACKOFF 配置。内部单次模型调用次数由 AGENTOS_RETRIES 控制。旧版 SQLite 数据库启动时会自动增加队列和重试字段。

模型调用使用 multiprocessing 的 spawn 模式单独启动进程。超时后会终止并回收该进程，避免后台调用继续占用执行槽位。每次调用会增加一次进程启动开销。自定义模型对象需要支持 spawn 序列化；内置 AnthropicModel 会在工作进程中重建 SDK 客户端。
### 故障注入（用于实验与演示）

```bash
# 第 5 次模型调用成功且结果落库后，SIGKILL 当前进程
AGENTOS_CRASH_AFTER_CALLS=5 python3 -m agentos run

# 前 2 次模型调用失败，验证重试
AGENTOS_INJECT_FAILURES=2 python3 -m agentos run

# 模拟慢模型，配合 1 秒超时验证超时处理
AGENTOS_INJECT_SLOW=2 AGENTOS_TIMEOUT=1 python3 -m agentos run
```

## 演示流程与指标

`python3 -m agentos demo` 会依次执行：

1. 生成 3 份课程 PDF 并提交；
2. 执行到第 5 次模型调用后强制杀死进程；
3. 重启，展示任务 1 不重复处理、任务 2 从检查点继续；
4. 再次提交相同 PDF，展示哈希去重；
5. 加入损坏 PDF，展示失败隔离；
6. 输出报告示例与指标。

指标说明：

- **恢复成功率**：崩溃时处于 `running` 的任务，重启后成功完成的比例。
- **重复模型调用次数**：总模型调用数 − 理论最少调用数（分块数 × 2），本实现为 0。
- **恢复耗时**：重启后完成剩余任务的时间。
- **故障下完成率**：成功产出报告的任务数 / 全部任务数。

## 使用真实模型

默认 `LocalModel` 是离线、确定性的抽取式实现，便于复现实验。
设置 `AGENTOS_MODEL=anthropic` 可切换到 Anthropic 官方 SDK：

```bash
pip install anthropic
export ANTHROPIC_API_KEY=...
AGENTOS_MODEL=anthropic python3 -m agentos run
# 可选：AGENTOS_MODEL_ID，默认 claude-opus-5-5
```

## 第一次迭代记录

迭代日期：2026-12-12
基线：仓库第一版可运行实现
目标：依据课程要求和小组总体方案，补齐第一版的文件接入、可恢复调度、输入可靠性和结果查看能力，同时保留单机、单 Agent、单执行槽位和 FIFO 范围。

| 对比项 | 第一版 | 第一次迭代 |
| --- | --- | --- |
| 资料接入 | 通过 submit 命令手动提交 | 新增 watch 命令，轮询指定目录第一层。文件大小和修改时间连续两次扫描稳定后自动入队，支持 PDF、TXT 和 Markdown |
| 调度与重试 | FIFO 队列按任务编号执行，模型调用内部重试耗尽后任务失败 | 持久化队列顺序。暂时性模型错误进入 retry_wait，采用退避时间后重新排到 FIFO 队尾，等待期间调度其他就绪任务 |
| 故障恢复 | 保存阶段及分块检查点，启动时恢复 running 任务 | 增加任务级重试轮次和重试时间字段。旧版 SQLite 数据库启动时自动迁移。进程恢复时保留原 FIFO 位置和检查点 |
| 进度与结果 | status 查看任务状态和报告路径 | status 展示摘要与复习题的分块进度、模型失败次数和任务重试轮次；新增 show 命令直接查看报告 |
| 输入版本 | 提交时按内容哈希去重 | 在文档解析前后复核 SHA-256，文件在排队或解析期间变化时停止任务并提示重新提交 |
| PDF 解析 | 内置轻量解析器优先，按提取字符数判断成功 | 优先尝试 pypdf 和系统 pdftotext，再回退到内置解析器。过滤常见控制乱码、替代字符和私用字符，避免明显不可读的文本继续进入摘要流程 |

### 操作系统设计对应

- 任务记录及其状态、阶段、错误、重试信息和检查点对应任务控制块及进程状态。
- queued 和 retry_wait 分别承载就绪任务与等待重试任务。队列顺序字段保证重试任务到期后重新排到队尾。
- Scheduler 仍使用一个执行槽位，逐个运行任务。延迟重试期间可以继续处理其他就绪任务。
- 每个已完成分块的摘要和复习题写入 SQLite，进程中断后从已保存结果恢复。
- Runtime 通过统一工具层读取登记资料、调用模型和写入报告，维持受控的工具访问路径。

目录监视采用标准库轮询，默认间隔 2 秒。结果展示使用 status 和 show 命令行入口，未增加额外 Web UI 依赖。

第一次迭代提交时完成了静态 Python 语法检查和 `git diff --check`，当时尚未运行项目测试套件。后续新增的自动化回归测试及人工演示步骤见 [test.md](test.md)。

本轮仍遵守第一版范围。扫描件 OCR、多 Agent 通信、分布式调度和向量记忆留作后续扩展。

## 第一版范围

单机、单 Agent、单执行槽位、统一模型接口、FIFO 调度、目录监视、任务状态持久化、检查点恢复、有限重试和报告查看。扫描件 OCR、多 Agent 通信、分布式调度与向量记忆仍作为后续扩展。

## 后续新增功能

第一次迭代提交后增加了以下能力：

- **模型超时隔离**：每次模型调用在独立子进程运行。调用超时会终止并回收子进程，避免原线程超时返回后模型请求仍在后台运行。自定义模型需要支持 `multiprocessing` 的 `spawn` 序列化。
- **桌面 GUI**：新增 `py -m agentos gui`，可添加资料、执行队列、查看状态/分块进度/日志和报告。
- **任务删除**：GUI 删除按钮或 `py -m agentos delete <任务号>` 可删除非运行中任务的数据库记录、分块、检查点和事件日志。已生成的报告文件保留。
- **自动化回归测试**：`py -m unittest discover -v` 验证超时子进程终止、GUI 工作线程中的进程调用，以及任务删除和运行中任务保护。

人工测试步骤和演示流程见 [test.md](test.md)。
