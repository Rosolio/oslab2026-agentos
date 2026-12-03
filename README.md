# 面向课程资料整理的可恢复 AgentOS

操作系统设计与实现（2026 春）期末大作业——第一版可运行实现。

用户提交课程资料 PDF，系统自动完成 **提取文本 → 生成知识点摘要 → 生成复习题 → 保存报告**。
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
python3 -m agentos status                        # 查看任务状态与报告路径
python3 -m agentos logs [任务号]                 # 查看运行日志
```

生成物默认位于 `agentos.db`（状态库）和 `workspace/`（Markdown 报告）。

> PDF 解析优先使用内置轻量解析器；对复杂 PDF 可安装 `pypdf`（`pip install pypdf`），
> 或确保系统有 `pdftotext`。扫描件与加密 PDF 不在第一版范围内。

## 模块划分

| 模块 | 文件 | 职责 |
| --- | --- | --- |
| 任务接口 | `agentos/cli.py` | 提交 PDF、查看状态/日志、启动调度 |
| 调度器 | `agentos/scheduler.py` | SQLite 持久化 FIFO 队列，启动时回收未完成任务 |
| 运行时 | `agentos/runtime.py` | 驱动 `extract → summarize → questions → write → done` 状态机 |
| 状态库 | `agentos/store.py` | 任务、分块、检查点、运行日志（SQLite） |
| 工具层 | `agentos/tools.py` | 文档读取、模型调用（超时/重试）、报告原子写入 |
| PDF 解析 | `agentos/pdf.py` | 内置解析 / pypdf / pdftotext 多级回退 |
| 模型接口 | `agentos/model.py` | `complete(system, user)` 统一接口 |

### 数据模型

- `tasks`：任务路径、标题、内容哈希、状态、当前阶段、重试次数、错误、报告路径。
- `chunks`：文本分块及其 `summary` / `questions`。分块级结果就是恢复检查点的最小粒度。
- `checkpoints`：阶段与分块进度快照。
- `events`：完整运行日志，`kind='model_call'` 用于统计模型调用次数。

## 故障恢复设计

| 异常情况 | 处理方式 |
| --- | --- |
| 程序被强制关闭 | 重启时把 `running` 任务退回队列，从 `stage` + 分块结果继续 |
| 模型调用超时 | 单次调用限时，失败后有限次重试；超过次数标记任务失败 |
| 文件重复提交 | SHA-256 内容哈希唯一约束，直接跳过 |
| 文件损坏 | 该任务进入 `failed`，记录原因，后续任务继续执行 |
| 结果写入崩溃 | 先写同目录临时文件并 `fsync`，再 `os.replace` 原子替换 |
| 任务失败阻塞 | 调度器只取 `queued` 任务，失败任务不会挡住 FIFO 队列 |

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

## 第一版范围

单机、单 Agent、单执行槽位、一个模型接口、FIFO 调度。暂不包含扫描件 OCR、
多 Agent 通信、分布式调度与向量记忆，这些留作后续扩展。
