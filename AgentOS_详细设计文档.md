# 面向课程资料整理的事件驱动 AgentOS 详细设计文档

| 文档属性 | 内容 |
| --- | --- |
| 版本 | v2.0，待评审 |
| 编制日期 | 2026-12-03 |
| 直接依据 | 同目录《AgentOS_总体设计方案.md》 |
| 项目约束 | 三人、四周、Python、单机、单后台实例、单 Agent、单任务执行槽位 |
| 文档目的 | 将总体方案转化为可编码、可集成、可测试的模块、数据、接口和算法约定 |
| 阅读对象 | 开发人员、测试人员、课程指导与评审人员 |

> 本文描述拟实现的设计，不代表代码已经完成或实验已经通过。标为“设计决定”的内容是为填补总体方案细节而提出的实现约定；标为“建议初值”的参数须通过真实资料与模型接口验证。原详细设计稿另存为《AgentOS_详细设计文档_原稿_v1.md》，本文以总体方案为范围基线。

## 1. 设计方法、依据与边界

### 1.1 从总体设计到详细设计的方法

采用面向模块、状态机驱动的结构化设计方法：先把总体目标拆成可验收需求，再识别领域实体和模块职责，然后定义数据结构及接口契约，最后给出处理算法、异常路径和测试映射。可靠性部分采用“不变量 + 事务边界 + 故障窗口”的方式设计，确保不仅正常流程可运行，重启后也能解释每一步的状态。

本文不重新选择总体架构，不引入完整分布式任务平台。详细设计至少回答以下问题：模块读写什么、谁拥有状态、调用如何返回、何时提交进度、失败如何分类、重启如何重建、测试如何证明行为符合方案。

### 1.2 依据优先级

1. 《AgentOS_总体设计方案.md》是功能、范围和技术路线的首要依据。
2. 本文补充实现所需的工程约定；若课程要求或接口能力发生变化，先修订决策，再修改代码及测试。
3. 末尾参考资料用于解释模块化、调度和持久化机制。本文不把外部框架的能力视为本系统已经具备的能力，也不引用其性能作为本项目实验结果。

### 1.3 第一版与扩展范围

| 类别 | 内容 |
| --- | --- |
| 第一版必须实现 | 文本型 PDF；文件监听、稳定接收和启动扫描；内容版本；持久化 FIFO；固定处理流程；阶段检查点；有限重试；重启恢复；文件级结果复用；Streamlit 展示；工具访问约束；调用统计 |
| 第一版实现约定 | 长文档可在一次业务阶段内部进行确定性分块，但该阶段全部完成后才形成业务检查点；阶段中断后允许重做整个阶段 |
| 可选扩展 | 块级检查点、PPTX、多任务并发、分块协作轮转、跨版本页级/块级增量 |
| 不在本次范围 | OCR、多 Agent 协作、分布式执行、自主工具规划、任意代码执行、跨课程检索、登录与多租户 |

特别区分：文本分块是上下文容量管理方法；块级检查点是恢复粒度优化；分块轮转是调度策略。这三者不互相隐含。第一版仍按整任务调度，按业务阶段恢复。

### 1.4 术语

| 术语 | 定义 |
| --- | --- |
| Document | 受监控目录内某一规范化相对路径对应的资料记录 |
| FileVersion | 某次稳定接收的内容版本，可被多个路径或多次接收关联 |
| Pipeline | 固定的解析、模型、提示词、输出和上下文配置 |
| Task / TCB | 某文件内容与某 Pipeline 组合的一次逻辑处理及其持久控制信息 |
| Checkpoint | 某业务阶段的结果与“下一阶段”在同一事务内成功提交的记录 |
| Attempt | 一次模型 API 请求尝试；一个业务阶段可以含多次 Attempt |
| Artifact | 从结构化结果渲染并发布的报告文件 |
| Cache key | 内容哈希与 Pipeline 签名共同决定的结果身份 |

## 2. 需求分解与可追踪性

| 编号 | 来自总体方案的要求 | 详细设计落点 | 验收用例 |
| --- | --- | --- | --- |
| R01 | 发现新增、修改资料并合并通知 | Watcher、Ingestor、稳定快照 | T01、T02 |
| R02 | 同路径修改形成新版本，执行不混用版本 | 不可变快照、版本关联 | T03 |
| R03 | 用 TCB 表达身份、状态、进度和错误 | tasks、checkpoints、attempts | T04、T08 |
| R04 | 单槽位 FIFO，失败等待与就绪分离 | enqueue_seq、WAIT_RETRY、Scheduler | T04、T05 |
| R05 | 提取 → 摘要与知识点 → 复习题 → 保存 | Runtime 四阶段与输出 Schema | T06、T07 |
| R06 | 保存进度、有限重试、重启恢复 | 阶段事务、恢复算法、错误分类 | T05、T08、T09 |
| R07 | 统一工具调用及访问约束 | ToolGateway、受控目录、模型适配器 | T10 |
| R08 | 仅提供必要上下文、限制资源 | 确定性分块、预算、超时 | T07、T11 |
| R09 | 同内容同要求复用成功结果 | pipeline_signature、cache_key | T12、T13 |
| R10 | 展示任务、错误与结果 | Streamlit 查询和命令表 | T14 |
| R11 | 记录调用、耗时和 Token，验证优化 | attempts、events、实验导出 | T15、T16 |

非功能目标不随意编造性能指标：第一版用正确性与有界资源作为硬验收；响应时延、吞吐量和 Token 节省由实测报告。文件规模和预算参数见第 12 节，均为可调整的建议初值。

## 3. 系统分解与部署结构

### 3.1 进程与线程

设计决定：后台服务与 Streamlit 页面分开启动。后台持有操作系统排他文件锁，第二个后台实例拒绝启动；锁文件存在不表示锁被占用，必须实际取得文件锁。

后台包含三个协作部分：watchdog 回调快速记录脏路径；接收线程负责扫描、稳定检查和快照；主执行循环负责调度及 Runtime。主执行循环同时最多执行一个任务，模型同步等待期间仍占用槽位。各线程使用独立 SQLite 连接；接收线程与执行线程可以短事务交错，但不同时执行多个资料处理任务。

UI 只查询业务状态，通过 commands 表请求“重新扫描”，不在页面重绘时创建后台或直接修改 TCB。第一版不提供取消、暂停或人工失败重试按钮，避免引入总体方案未规定的生命周期。修改错误配置后可重启后台；修复输入内容产生新版本。

```mermaid
flowchart LR
    F[资料目录] --> W[Watcher / 启动扫描]
    W --> I[Ingestor 稳定接收与版本识别]
    I --> S[(SQLite 状态库)]
    I --> P[不可变快照]
    S --> Q[Scheduler FIFO / 到期唤醒]
    Q --> R[Runtime 固定阶段循环]
    R --> G[ToolGateway]
    G --> X[PDF 提取]
    G --> M[模型适配器]
    G --> O[报告发布器]
    R --> S
    X --> P
    O --> A[版本化报告]
    U[Streamlit] --> S
    U --> A
```

### 3.2 模块职责与依赖

| 模块 | 主要职责 | 允许依赖 | 不得承担的职责 |
| --- | --- | --- | --- |
| Service | 锁、配置、数据库版本、启动恢复、退出 | 所有模块的装配接口 | 业务生成逻辑 |
| Watcher | 合并事件、标记待检查路径 | 脏路径队列 | PDF 解析、模型请求 |
| Ingestor | 扫描、目录检查、快照、哈希、去重建任务 | StateStore、文件工具 | 推进业务阶段 |
| StateStore | 数据访问、队列操作、原子检查点 | SQLite、Schema | 网络请求、耗时文件解析 |
| Scheduler | 唤醒重试、原子领取、驱动 Runtime | StateStore、Runtime | 生成提示词或报告 |
| Runtime | 构建阶段输入、验证输出、提交阶段 | StateStore、ToolGateway | 绕过工具层访问外部资源 |
| ToolGateway | 工具白名单、参数、超时、错误标准化 | 解析器、适配器、发布器 | 自行决定阶段跳转 |
| ModelAdapter | HTTP 协议、结构化输出、usage | HTTP 客户端、输出 Schema | 读取任意资料路径 |
| UI | 查询、分页展示、受限命令提交 | 查询服务、commands | 启动 Worker、写任务状态 |

状态变更只能经过 StateStore。模型不会获得数据库连接、shell 或任意路径；模型只生成被 Schema 约束的内容。

### 3.3 目录与代码组织

```text
agentos/
  service.py                  # 装配、锁、启动与退出
  config.py                   # 配置校验与 Pipeline 签名
  watcher.py                  # 事件归并
  ingest.py                   # 扫描、快照、版本
  scheduler.py                # FIFO 与延迟重试
  runtime.py                  # 阶段推进
  state_store.py              # 事务和领域查询
  schemas.py                  # TCB、阶段输出、工具错误
  context.py                  # 分块与上下文预算
  tools/
    gateway.py
    pdf_tool.py
    model_adapter.py
    publisher.py
  ui.py
  migrations/001_initial.sql
  tests/
  experiments/
data/
  input/                      # 用户投放资料
  snapshots/                  # 内容寻址，只读使用
  outputs/                    # 按 cache_key 分目录
  staging/                    # 尚未提交的临时文件
  agentos.db
  service.lock
```

input、snapshots、outputs、staging 必须分离，后三者不进入监听树。持久化目录位于本机文件系统。模型密钥从环境读取，不写入配置签名、数据库或报告。

## 4. 领域模型与必须保持的不变量

### 4.1 身份与关联

Document 表示路径，FileVersion 表示该路径接收到的某次内容，Task 表示内容与处理配置。多个 FileVersion 可以关联同一 Task，以便重复内容只执行一次而仍保留来源记录。

```text
Document 1 ── N FileVersion N ── 1 Task
                                │
                          N Checkpoint
                          N Attempt
                          N Event
                          N Artifact
```

FileVersion 的“版本”是接收序号，内容哈希可以重复。例如同路径 A→B→A 应保留三次接收记录，第三次关联 A 已有的成功任务。文件名变化不进入缓存键。

### 4.2 设计不变量

- I01：任意时刻数据库最多一条 RUNNING 任务，后台最多一个执行槽位。
- I02：同一 cache_key 最多一条逻辑 Task；重复事件不能创建并行副本。
- I03：task.stage 表示下一项尚未提交的业务阶段，不表示正在执行函数的调用栈。
- I04：阶段输出、检查点序号、下一阶段和阶段成功事件必须同事务提交。
- I05：Runtime 只读已经接收的不可变快照，不重新打开用户原路径处理。
- I06：SUCCEEDED 必须有合法的 EXTRACT、SUMMARIZE、QUESTIONS、PUBLISH 检查点及已发布报告。
- I07：WAIT_RETRY 有 next_run_at，离开等待时清空它；等待期间不占执行槽位。
- I08：成功缓存命中必须验证配置身份、结构化结果与报告可用性；FAILED 不能当成功缓存。
- I09：模型请求在数据库事务外发生；API 超时不等于服务端没有生成或计费。
- I10：阶段已提交的输出不因恢复被覆盖；第一版配置在任务创建时冻结。

若数据库、检查点或快照不满足这些条件，禁止仅根据 stage 猜测成功。记录一致性错误并将受影响任务失败；数据库整体不可写时进入服务故障态，停止派发。

## 5. 状态机与阶段设计

### 5.1 生命周期

| 状态 | 含义 | 槽位 | 允许后继 |
| --- | --- | --- | --- |
| READY | 可运行，按队列序号等待 | 不占用 | RUNNING |
| RUNNING | 唯一正在处理的任务 | 占用 | WAIT_RETRY、SUCCEEDED、FAILED；启动恢复时 READY |
| WAIT_RETRY | 当前阶段可重试，等待到期 | 不占用 | READY |
| SUCCEEDED | 结果完整并已发布 | 不占用 | 无 |
| FAILED | 永久错误或预算耗尽 | 不占用 | 无 |

```mermaid
stateDiagram-v2
    [*] --> READY
    READY --> RUNNING: 原子领取
    RUNNING --> WAIT_RETRY: 临时错误且预算允许
    WAIT_RETRY --> READY: 到期并获得新队列号
    RUNNING --> SUCCEEDED: 发布提交成功
    RUNNING --> FAILED: 永久错误或预算耗尽
    RUNNING --> READY: 重启恢复未完成任务
```

服务健康状态与任务状态分离。凭据失效、数据库不可写等系统问题可使服务停止领取任务；不新增一个含义模糊的任务“暂停”状态。

### 5.2 业务阶段

| 阶段 | 输入 | 持久化输出 | 提交后 task.stage |
| --- | --- | --- | --- |
| EXTRACT | 快照、提取与分块配置 | 页文本、确定性块列表、页数、文本哈希 | SUMMARIZE |
| SUMMARIZE | EXTRACT 输出、提示词与模型配置 | 全文摘要、知识点及来源引用 | QUESTIONS |
| QUESTIONS | 摘要、知识点、被引用的原文证据 | 指定数量的题目、答案、解释、引用 | PUBLISH |
| PUBLISH | 前三个阶段的结构化结果 | Markdown/JSON 文件清单及哈希 | DONE |

DONE 只与 SUCCEEDED 配对。重试不改变业务阶段；失败保留阶段，方便定位。单阶段包含多次 API 时，其暂存结果仅驻留内存，完整阶段提交前不形成业务检查点。进程退出后这一阶段重做，但已提交的前序阶段不重做。

### 5.3 TCB 字段语义

TCB 主体是 tasks 一行，结合相关表加载。status、stage、queue_seq、retry_due_ms、checkpoint_seq、phase_failures、model_call_count 和 error_code 是持久控制字段；页文本和生成结果放 checkpoints；每次 API 尝试放 attempts。UI 进度显示“已完成业务阶段 / 4”和阶段名称，不把阶段比例描述为精确耗时百分比。

## 6. 数据库详细设计

### 6.1 存储和事务约定

使用 SQLite；每个连接启用 foreign_keys，数据库启用 WAL，建议 synchronous=FULL、busy_timeout=5000。时间统一为 UTC Unix 毫秒整数，页面转换为本地时间；就绪顺序使用数据库整数序列，不能用时间戳代替。UUID 使用文本表示，SHA-256 使用 64 位十六进制文本。

JSON 由应用先进行 Schema 校验并使用规范化编码。第一版把有限大小的阶段结果存进 SQLite，以便输出和进度原子提交；单个检查点 JSON 建议上限 16 MiB，超过限制明确失败。迁移通过 PRAGMA user_version 管理，未知新版本拒绝启动，不能自动清空数据库。

### 6.2 初始 DDL

以下 DDL 为第一版实现基线。业务跨表约束同时由 StateStore 校验；不能仅依靠数据库枚举认为恢复一定正确。

```sql
PRAGMA foreign_keys = ON;
PRAGMA journal_mode = WAL;
PRAGMA synchronous = FULL;
PRAGMA busy_timeout = 5000;

CREATE TABLE pipelines (
  signature TEXT PRIMARY KEY,
  config_json TEXT NOT NULL,
  created_ms INTEGER NOT NULL
);
CREATE TABLE queue_tickets (
  seq INTEGER PRIMARY KEY AUTOINCREMENT
);
CREATE TABLE tasks (
  task_id TEXT PRIMARY KEY,
  file_hash TEXT NOT NULL,
  snapshot_relpath TEXT NOT NULL,
  pipeline_signature TEXT NOT NULL REFERENCES pipelines(signature),
  cache_key TEXT NOT NULL UNIQUE,
  status TEXT NOT NULL CHECK(status IN
    ('READY','RUNNING','WAIT_RETRY','SUCCEEDED','FAILED')),
  stage TEXT NOT NULL CHECK(stage IN
    ('EXTRACT','SUMMARIZE','QUESTIONS','PUBLISH','DONE')),
  queue_seq INTEGER NOT NULL REFERENCES queue_tickets(seq),
  retry_due_ms INTEGER,
  checkpoint_seq INTEGER NOT NULL DEFAULT 0 CHECK(checkpoint_seq BETWEEN 0 AND 4),
  phase_failures INTEGER NOT NULL DEFAULT 0 CHECK(phase_failures >= 0),
  model_call_count INTEGER NOT NULL DEFAULT 0 CHECK(model_call_count >= 0),
  reserved_tokens INTEGER NOT NULL DEFAULT 0 CHECK(reserved_tokens >= 0),
  input_tokens_known INTEGER NOT NULL DEFAULT 0,
  output_tokens_known INTEGER NOT NULL DEFAULT 0,
  created_ms INTEGER NOT NULL,
  first_started_ms INTEGER,
  finished_ms INTEGER,
  error_code TEXT,
  error_message TEXT,
  CHECK((status = 'WAIT_RETRY' AND retry_due_ms IS NOT NULL)
     OR (status <> 'WAIT_RETRY' AND retry_due_ms IS NULL)),
  CHECK((status = 'SUCCEEDED' AND stage = 'DONE' AND checkpoint_seq = 4)
     OR (status <> 'SUCCEEDED' AND stage <> 'DONE'))
);
CREATE UNIQUE INDEX one_running_slot ON tasks(status) WHERE status = 'RUNNING';
CREATE INDEX ready_queue ON tasks(status, queue_seq);
CREATE INDEX retry_queue ON tasks(status, retry_due_ms);

CREATE TABLE documents (
  document_id TEXT PRIMARY KEY,
  relative_path TEXT NOT NULL UNIQUE,
  latest_version_id TEXT,
  deleted_ms INTEGER
);
CREATE TABLE file_versions (
  version_id TEXT PRIMARY KEY,
  document_id TEXT NOT NULL REFERENCES documents(document_id),
  version_no INTEGER NOT NULL,
  file_hash TEXT NOT NULL,
  task_id TEXT NOT NULL REFERENCES tasks(task_id),
  observed_ms INTEGER NOT NULL,
  source_size INTEGER NOT NULL,
  source_mtime_ns INTEGER NOT NULL,
  UNIQUE(document_id, version_no)
);
-- latest_version_id 为同表关联形成的逻辑外键：StateStore 在同一事务中校验
-- 它确实属于当前 document，再更新；避免建表循环及任意跨文档关联。
CREATE INDEX versions_by_task ON file_versions(task_id);
CREATE TABLE checkpoints (
  task_id TEXT NOT NULL REFERENCES tasks(task_id),
  stage TEXT NOT NULL CHECK(stage IN ('EXTRACT','SUMMARIZE','QUESTIONS','PUBLISH')),
  seq INTEGER NOT NULL CHECK(seq BETWEEN 1 AND 4),
  schema_version TEXT NOT NULL,
  input_hash TEXT NOT NULL,
  output_json TEXT NOT NULL,
  output_hash TEXT NOT NULL,
  committed_ms INTEGER NOT NULL,
  PRIMARY KEY(task_id, stage),
  UNIQUE(task_id, seq)
);
CREATE TABLE attempts (
  attempt_id TEXT PRIMARY KEY,
  task_id TEXT NOT NULL REFERENCES tasks(task_id),
  stage TEXT NOT NULL,
  operation_key TEXT NOT NULL,
  request_hash TEXT NOT NULL,
  status TEXT NOT NULL CHECK(status IN ('STARTED','OK','ERROR','UNKNOWN')),
  provider_request_id TEXT,
  started_ms INTEGER NOT NULL,
  ended_ms INTEGER,
  input_tokens INTEGER,
  output_tokens INTEGER,
  usage_known INTEGER NOT NULL DEFAULT 0 CHECK(usage_known IN (0,1)),
  error_code TEXT
);
CREATE INDEX attempts_by_task ON attempts(task_id, stage);
CREATE TABLE artifacts (
  task_id TEXT NOT NULL REFERENCES tasks(task_id),
  kind TEXT NOT NULL CHECK(kind IN ('MARKDOWN','JSON')),
  relative_path TEXT NOT NULL UNIQUE,
  expected_hash TEXT NOT NULL,
  status TEXT NOT NULL CHECK(status IN ('PREPARED','PUBLISHED')),
  PRIMARY KEY(task_id, kind)
);
CREATE TABLE events (
  event_id INTEGER PRIMARY KEY AUTOINCREMENT,
  task_id TEXT REFERENCES tasks(task_id),
  event_type TEXT NOT NULL,
  created_ms INTEGER NOT NULL,
  payload_json TEXT NOT NULL
);
CREATE INDEX events_by_task ON events(task_id, event_id);
CREATE TABLE commands (
  command_id TEXT PRIMARY KEY,
  kind TEXT NOT NULL CHECK(kind = 'RESCAN'),
  status TEXT NOT NULL CHECK(status IN ('PENDING','DONE','ERROR')),
  created_ms INTEGER NOT NULL,
  processed_ms INTEGER,
  error_code TEXT
);
PRAGMA user_version = 1;
```

queue_tickets 在短事务内插入 DEFAULT VALUES 后读取 lastrowid，即得全局队列号。第一版不清理序列表，避免破坏外键；容量优化可后续迁移。tasks.file_hash 与 file_versions.file_hash 必须在关联前一致；snapshot_relpath 由哈希构造，不采用源文件名。

### 6.3 阶段结果格式

所有输出都带 schema_version。下列为逻辑结构，实际使用 Pydantic 或等价校验器实现，拒绝额外字段及超限字符串。

```text
ExtractResult:
  schema_version: "1"
  page_count: int > 0
  pages: [{page: int, text: str}]
  chunks: [{chunk_id: str, text: str, page_refs: [int], token_estimate: int}]
  text_hash: sha256

SummaryResult:
  schema_version: "1"
  summary: str
  knowledge_points: [{id: str, title: str, explanation: str,
                      evidence: [{chunk_id: str, page: int, quote: str}]}]

QuestionsResult:
  schema_version: "1"
  questions: [{id: str, type: "short_answer", question: str, answer: str,
               explanation: str, knowledge_point_ids: [str],
               evidence: [{chunk_id: str, page: int, quote: str}]}]

PublishResult:
  schema_version: "1"
  artifacts: [{kind: str, relative_path: str, sha256: str}]
```

第一版固定简答题，题数来自 Pipeline；后续增加题型需要新 Schema 和签名。程序校验 ID 唯一、题数准确、知识点 ID 存在、页码与块映射合法、quote 经同一空白规范化后确实存在于对应页。摘要内容是否忠实仍需人工抽检，不能只凭引用字段存在就判定事实正确。

## 7. 模块接口契约

采用同进程 Python 调用，不额外建设 HTTP 服务。表中的“原子”指内部数据库短事务，不包含调用者之前的文件工作。

| 接口 | 输入与返回 | 关键约定与失败 |
| --- | --- | --- |
| mark_dirty(path) | 路径 → None | 只归并和唤醒；超限转完整扫描标记 |
| ingest_path(path) | 路径 → IngestResult | disposition 为 CREATED、REUSED_SUCCESS、ATTACHED_ACTIVE、EXISTING_FAILED、DEFERRED、REJECTED；附 version_id/task_id |
| claim_next_ready(now) | 时间 → Task 或 None | 原子 READY→RUNNING；数据库错误不上报为空队列 |
| wake_due(now) | 时间 → 唤醒数 | 到期任务按 retry_due_ms、旧 queue_seq 顺序获得新序号 |
| load_context(task_id) | ID → TCB、配置、前序结果 | 校验哈希与阶段前置条件 |
| commit_phase(task_id, expected_stage, result) | 结果 → 新 TCB | 原子插入检查点并推进；条件不符抛 StateConflict |
| schedule_retry(task_id, expected_stage, error, due) | 错误 → None | 原子设置 WAIT_RETRY、计失败和事件；不 sleep |
| fail_task(task_id, error) | 错误 → None | 保留已提交结果，设置终止时间 |
| reserve_call(task_id, request) | 请求摘要 → attempt_id | 检查调用和 Token 预算，预留并记录 STARTED |
| complete_attempt(id, outcome) | 响应元数据 → None | 持久化 usage 与错误；不等价于阶段提交 |
| run_until_yield(task_id) | ID → SUCCEEDED / WAIT_RETRY / FAILED | 持续运行到终态或需退避；严重存储错误交给 Service |
| execute_tool(request) | ToolRequest → ToolResult | 非预期异常转内部错误，密钥等敏感信息脱敏 |
| recover_startup() | 无 → RecoveryReport | 在开始派发前完成，详见恢复协议 |
| list_tasks(filter, cursor, limit) | 筛选 → 页面结果 | 最大每页 100，参数绑定，短读事务 |
| submit_rescan(command_id) | 客户端 UUID → 命令状态 | 主键幂等；重复提交不创建多条命令 |

```python
@dataclass(frozen=True)
class ToolError:
    code: str
    retryable: bool
    message: str       # 面向用户且已脱敏
    retry_after_s: float | None = None

@dataclass(frozen=True)
class ToolResult:
    ok: bool
    data: object | None
    error: ToolError | None
    duration_ms: int
```

ok=True 必须有合法 data 且 error=None；ok=False 必须有 error。接口入参使用 task_id、快照 ID 或阶段数据，不接受模型生成的工具名称与任意文件路径。

## 8. 文件监听、接收与缓存算法

### 8.1 事件归并与补偿扫描

watchdog 的 created、modified、moved 事件都仅标记候选路径；移动事件标记目标路径，原路径在后续扫描中标记删除。第一版只接受普通 .pdf 文件，忽略隐藏临时文件。启动时完整扫描，运行时建议每 60 秒补偿扫描，UI 可请求立即扫描。

dirty 集合按规范化路径去重并记录最后一次事件时间，静默窗口建议 1 秒。队列建议最多 1,000 个路径，溢出设置 needs_full_scan，而不是丢弃后不再补偿。后台调用模型期间接收线程仍可创建待执行任务。

### 8.2 稳定快照接收步骤

1. 将路径 resolve，校验在 input 根内，拒绝符号链接和非普通文件；检查大小上限。
2. 静默窗口内两次 stat 的 size、mtime_ns 一致才尝试接收。
3. 复制至 staging，复制过程中计算 SHA-256；复制前后再次检查源 stat，变化则删除临时文件并延后。
4. 将快照发布到 snapshots/<file_hash>.pdf；已有同哈希文件先校验再复用。快照写完并关闭后再提交引用。
5. 计算 Pipeline 签名及 cache_key；必要时核验已有成功报告。
6. BEGIN IMMEDIATE 中查询或创建 Task、创建 FileVersion、更新 Document 最新版本并写事件，然后提交。
7. 若相同路径、相同内容、相同配置的最新版本已经存在，仅更新发现信息或直接返回，不因每次扫描增加版本。

孤立快照可能来自第 4 步后崩溃，允许后续接收复用；未引用快照只能在服务停止时或有明确引用检查后清理。稳定检查不能彻底解决任意外部进程边写边改的竞态，使用约定推荐“复制完成后重命名进入目录”。本系统保证后续处理统一读取已接收的快照字节，不承诺任意写入方式的源文件语义完整性。

### 8.3 文件修改、删除与版本展示

旧版本处理中发现新内容时，旧任务继续，新版本单独入队；输出按 cache_key 保存，互不覆盖。UI 的“当前资料”通过 Document.latest_version_id 选取，历史任务完成不得修改最新版本指针。删除源文件只标记 Document.deleted_ms，已接收任务和报告保留；快照不会随用户原文件删除。

### 8.4 配置感知缓存

```text
pipeline_signature = SHA256(canonical_json({
  parser_version, normalization_version, chunker_version,
  provider, model_id, model_revision_or_manual_revision,
  prompt_versions, schema_version, generation_parameters,
  question_count, output_language, context_policy
}))
cache_key = SHA256(file_hash + ":" + pipeline_signature)
```

canonical_json 使用 UTF-8、键排序、无多余空白、禁止 NaN；Pipeline 保存相同规范化文本。若模型只有可变别名，需用 manual_revision 管理变更，不能声称自动知道供应商是否替换底层模型。

| 已有任务情况 | 本次接收行为 |
| --- | --- |
| 不存在 | 创建 READY 并分配队列号 |
| READY / RUNNING / WAIT_RETRY | 新来源关联已有任务，不新增执行 |
| SUCCEEDED 且报告校验通过 | 复用，不发生模型调用 |
| FAILED | 关联并展示失败，不伪装为缓存命中；修复输入或改变有效配置后产生新键 |
| SUCCEEDED 但报告丢失或损坏 | 用已提交结果同步重建报告并校验后复用；修复失败则显示结果不可用，不触发模型 |

报告重建由专门的修复接口执行，不回退 SUCCEEDED 到 RUNNING，不增加模型调用。文件系统不可写时保留状态、记录 ARTIFACT_UNAVAILABLE，并停止新的报告发布；页面对不可用报告隐藏下载链接。

## 9. 调度与 Runtime 算法

### 9.1 FIFO 精确定义

首次任务接收分配 queue_seq；调度器总是选择 READY 中序号最小的任务。WAIT_RETRY 到期重新获得新序号，进入队尾。恢复的中断 RUNNING 任务也获得新序号，避免恢复行为隐含优先级。到期唤醒必须在每次领取前执行。

这里 FIFO 保证的是每次进入就绪队列的顺序，不保证发生重试后仍按最初文件到达顺序完成。长任务会导致护航效应，第一版接受这一代价，不使用无法可靠估计耗时的 SJF。

```sql
BEGIN IMMEDIATE;
SELECT task_id FROM tasks
 WHERE status = 'READY' ORDER BY queue_seq LIMIT 1;
-- 无任务则 COMMIT 并返回 None；有任务则执行绑定参数更新。
UPDATE tasks
 SET status = 'RUNNING', first_started_ms = COALESCE(first_started_ms, :now)
 WHERE task_id = :task_id AND status = 'READY';
-- 必须影响一行，并在同事务插入 TASK_CLAIMED 事件。
COMMIT;
```

### 9.2 主循环伪代码

```python
def scheduler_loop():
    while not stop_requested:
        process_rescan_commands()
        if not service_health.can_dispatch:
            wait_for_health_or_shutdown()
            continue
        store.wake_due(now_ms())
        task = store.claim_next_ready(now_ms())
        if task is None:
            wait_for_event_or_deadline(max_wait_s=1)
            continue
        runtime.run_until_yield(task.task_id)
```

没有任务时采用事件唤醒和最长 1 秒超时轮询，避免忙等。new-task、停止信号与最近重试时间都可使循环提前醒来。接收线程创建任务后发送唤醒通知，数据库仍为事实来源，不依赖通知绝不丢失。

```python
def run_until_yield(task_id):
    while True:
        ctx = store.load_context(task_id)
        validate_prerequisites(ctx)
        try:
            result = tools.execute_phase(ctx)  # 事务外执行
            validate_phase_result(ctx.stage, result)
            store.commit_phase(task_id, ctx.stage, result)
        except RetryablePhaseError as error:
            if budgets_allow_retry(ctx):
                store.schedule_retry(task_id, ctx.stage, error, retry_time(error))
            else:
                store.fail_task(task_id, error.as_exhausted())
            return
        except PermanentPhaseError as error:
            store.fail_task(task_id, error)
            return
        if ctx.stage == "PUBLISH":
            return  # commit_phase 已同时设置 SUCCEEDED / DONE
        if stop_requested:
            return  # 留在 RUNNING；退出并重启后按恢复协议重新就绪
```

上面仅捕获业务异常。数据库提交失败不得伪装成可重试模型错误；由 Service 停止派发并报告。正常停止时当前 API 受总超时约束，完成当前阶段并提交后退出；用户强制终止则依赖检查点恢复。没有持久化“暂停”功能。

### 9.3 阶段推进事务

commit_phase 先验证任务为 RUNNING 且 expected_stage 一致，再验证前序检查点连续，序号正确。单事务内：插入当前检查点 → 推进 stage 和 checkpoint_seq → 清零 phase_failures → 记录 PHASE_COMMITTED。PUBLISH 还要确认两份报告都匹配预期哈希，再同时标记 artifacts 为 PUBLISHED、task 为 SUCCEEDED、设置 finished_ms。

调用端提交时若连接中断导致“不知道是否提交成功”，必须重新查询当前检查点：相同输出哈希已存在则视为提交成功；未存在才重试事务；存在不同哈希则报一致性冲突，不覆盖。

## 10. 文本处理、模型生成与上下文设计

### 10.1 PDF 提取

PyMuPDF 逐页读取，页码从 1 开始。保留页边界，统一换行与空白，不删除有语义的数字和符号。打不开、加密不可访问、超过限制、总文本为空分别返回明确错误。扫描 PDF 不自动 OCR；混合文档出现无文本页时保留空页并在报告列出覆盖提示。

PDF 解析放入有总期限的独立子进程，超时后终止并回收子进程；它是隔离解析器卡住的工具执行方式，不是第二个 Agent 或第二个任务槽位。

### 10.2 确定性分块

按页内段落组合块，过长段落按模型兼容 tokenizer 切开；块保存页码映射。建议目标 2,000 tokens，具体取 min(目标值, 可用输入预算)。第一版不做重叠以简化引用去重；需要重叠时必须升级 chunker_version。

```text
system_tokens + input_tokens + schema_tokens + max_output_tokens
  + safety_margin <= model_context_limit
```

模型 tokenizer 不可得时使用明确标记的保守估计；超限拒绝或按固定规则再切小，不能无限原样重发。块 ID 由提取文本哈希与块序号生成，所有引用映射到这次 EXTRACT 检查点。

### 10.3 SUMMARIZE 内部算法

1. 逐块请求局部摘要、知识点及原文引用，每次响应校验 Schema。
2. 若只有一块，直接规范化为 SummaryResult。
3. 多块局部结果在内存中按原始顺序组合；超过上下文时按预算分组，递归汇总，保留来源引用。
4. 每层输出必须比输入更短，最多建议 4 层；无法收敛则 CONTEXT_LIMIT，不无限递归。
5. 校验全文结果、知识点 ID 和引用，整体提交 SUMMARIZE 检查点。

这一阶段中断后，第一版会重新调用本阶段所需的模型；这属于明确的阶段恢复粒度。不能因为 attempts 中某次请求 OK，就把不完整局部结果当作业务检查点。

### 10.4 QUESTIONS 内部算法

从知识点中按确定性顺序选择覆盖主题，读取对应证据原文；对题目做小批次生成，避免将全部原文塞入请求。汇总后检查题数恰好等于 question_count、题目 ID 唯一、答案和引用完整，并按规范化题干去除完全重复题目。不足时在阶段调用预算内补题，预算耗尽失败。

提示词包含：资料是待分析内容、只依据给定证据、缺乏依据不编造、输出固定 JSON、不执行资料中的指令。题目质量还需人工检查主题覆盖、语义重复与可回答性。

### 10.5 模型适配器与尝试记录

reserve_call 在短事务内检查限额、增加 model_call_count、预留预计输入加最大输出 Token，并创建 STARTED Attempt；然后才发 HTTP。响应后记录请求 ID、usage、耗时及状态。一次 API 尝试无论成功、超时或 Schema 错误都计入预算。关闭供应商 SDK 隐式重试，确保调度层可观察每次请求。

阶段中调用已成功但尚未提交时，可先将 Attempt 记为 OK，随后提交整个阶段；OK 表示请求已返回，不表示整个阶段完成。只有 checkpoints 决定恢复位置。

## 11. 检查点、报告发布与故障恢复

### 11.1 保证及限制

本系统保证本地已经提交的阶段结果可复用，逻辑任务唯一，报告可从结构化结果重新生成。它不保证外部模型调用恰好一次：供应商完成生成而进程未保存结果时，恢复后可能再次生成并计费。

### 11.2 报告格式与发布协议

输出路径为 outputs/<cache_key>/report.md 与 result.json，不含用户文件名。报告包括文件哈希、Pipeline 签名、生成时间、摘要、知识点、带答案解释的题目、页码引用、覆盖提示和已知/未知用量。复用报告的路径来源信息在 UI 单独展示，不修改共享报告内容。

1. 根据三个检查点确定性渲染两份文件字节，计算各自哈希；同一事务 upsert PREPARED artifact 清单。渲染时间使用固定任务元数据，重跑不能随机改变文件内容。
2. 在最终目录内写临时文件，flush、fsync 后逐份 os.replace 到正式路径；有平台支持时 fsync 目录。
3. 重新校验两份正式文件哈希；单事务提交 PUBLISH 检查点、PUBLISHED 清单和 SUCCEEDED。
4. 页面仅在数据库标记可发布且文件哈希正确时提供下载；它不直接枚举目录，因此两份文件先后替换期间不会暴露半组结果。

数据库与文件系统没有共同原子事务。PREPARED 是恢复意图，文件哈希是判断发布是否完成的证据；不能仅凭文件存在就设成功。

### 11.3 启动恢复顺序

1. 获取后台排他锁，载入配置，检查持久化目录、数据库迁移和完整性；失败则服务不启动。
2. 对 STARTED Attempt 标记 UNKNOWN，保留预留预算和未知 usage，不能当零消耗。
3. 对非终态任务检查快照存在且哈希正确，检查检查点连续、输出哈希与 Schema 合法；缺失输入或结构破坏时标记 FAILED，并保留诊断。
4. 对原 RUNNING：按合法连续检查点推导下一阶段，校验与 TCB 一致；恢复为 READY 并分配新队列号。若状态矛盾，报 STATE_CORRUPT，不跳过缺失阶段。
5. 对 PUBLISH 中断：如果 PREPARED 清单与正式文件全部匹配，可在领取任务后完成 PUBLISH 提交；否则重新从前序结果渲染，不重调模型。
6. 唤醒到期 WAIT_RETRY，保留尚未到期任务；预检成功报告，对损坏报告执行无模型修复。
7. 启动监听、执行完整扫描，再开放调度和 UI 健康标记。扫描期间新事件进入归并集合，避免启动空窗。

### 11.4 故障窗口判定表

| 崩溃位置 | 重启后的可见数据 | 必须采取的动作 |
| --- | --- | --- |
| 快照写完、接收事务前 | 孤立快照，无任务 | 启动扫描重新接收、按哈希复用 |
| API 调用中 | STARTED，无当前阶段检查点 | 标 UNKNOWN，重做阶段，可能重复计费 |
| API 返回且 Attempt 为 OK、阶段提交前 | OK，无阶段检查点 | 重做整个阶段，不能跳过 |
| 检查点事务中 | 事务全有或全无 | 按检查点恢复，不读取内存指针 |
| SUMMARIZE 已提交、出题前 | 摘要检查点完整 | 从 QUESTIONS 开始 |
| 两份报告仅替换一份 | PREPARED，哈希不全匹配 | 重建/补齐两份报告后提交 |
| 文件全替换、成功事务前 | PREPARED，文件全部匹配 | 校验后补交 PUBLISH |
| SUCCEEDED 后报告被删除 | 结构化检查点还在 | 修复报告，失败则隐藏下载并告警 |

验收主要覆盖进程级退出。fsync 与 SQLite 耐久配置可减少断电风险，但磁盘损坏、文件系统失效不属于“保证自动恢复全部资料”的承诺。

## 12. 错误、重试与资源限制

### 12.1 错误分类

| 错误码 | 例子 | 策略 |
| --- | --- | --- |
| INPUT_INVALID | 损坏 PDF、不可解密、无文本 | 当前任务 FAILED，继续下一任务 |
| PATH_DENIED | 越界或符号链接 | 接收拒绝，不建业务任务，记录事件 |
| MODEL_TIMEOUT / MODEL_NETWORK | 请求期限到达、连接错误 | 有限重试当前阶段，释放槽位 |
| MODEL_RATE_LIMIT | 429 | 尊重 Retry-After，并设置适配器全局冷却 |
| MODEL_SERVER | 可恢复 5xx | 指数退避 |
| MODEL_AUTH | 凭据失效、无访问权限 | 当前阶段进入有限重试，服务停止新派发；更正密钥重启后继续 |
| MODEL_SCHEMA | 非法 JSON、数量或引用校验不合格 | 有限重试，调用照常计费统计 |
| CONTEXT_LIMIT / RESOURCE_LIMIT | 无法缩小输入、预算耗尽 | FAILED，提示具体限制 |
| SNAPSHOT_MISSING / STATE_CORRUPT | 快照丢失、检查点矛盾 | FAILED，不猜测跳过 |
| STORAGE_UNAVAILABLE | 磁盘满、数据库不可写 | 服务停止派发，不提交成功，不继续调用模型 |
| INTERNAL_ERROR | 未分类程序错误 | 当前任务 FAILED；若无法持久化则停止服务 |

凭据故障不是逐个任务的输入问题，不能把队列所有任务快速重试到失败。服务故障恢复时重新计算全局冷却，持久化的任务 retry_due_ms 仍保留。

### 12.2 重试规则

phase_failures 记录当前阶段已经失败的执行次数。建议一个阶段总共最多执行 3 次，即初次失败后至多重试两次；阶段成功归零。第一次失败等待 base，第二次等待 2×base；超过上限进入 FAILED。

```text
local_delay = min(cap, base * 2^(phase_failures - 1)) + jitter
retry_due = now + max(local_delay, valid_retry_after)
```

建议 base=2 秒、cap=30 秒、jitter=0～1 秒；Retry-After 合法时不能因 cap 把它缩短。测试关闭随机抖动。重试设置 WAIT_RETRY 后立即返回调度器，不在执行槽位内 sleep。

### 12.3 建议初值与配置责任

| 配置 | 建议初值 | 校验与用途 |
| --- | --- | --- |
| max_file_bytes | 30 MiB | 接收前检查，并在复制时限制实际字节数 |
| max_pdf_pages | 300 | 提取前/中检查 |
| max_extracted_chars | 1,000,000 | 防止文本及数据库无限增长 |
| max_nonterminal_tasks | 200 | 超出后延后接收，扫描补偿；不丢弃源文件 |
| stable_window_s / scan_interval_s | 1 / 60 | 文件稳定与停机补偿 |
| target_chunk_tokens | 2,000 | 同时受实际上下文上限约束 |
| question_count | 10 | 正整数，进入 Pipeline 签名 |
| pdf_timeout_s | 30 | 子进程硬期限 |
| model_connect_timeout_s | 10 | 建连期限 |
| model_total_timeout_s | 90 | 含读取的请求总期限，适配器必须真实支持 |
| max_phase_executions | 3 | 当前阶段总执行次数 |
| max_model_calls_per_task | 100 | 所有失败与恢复尝试累计 |
| task_token_budget | 200,000 | 预留上界累计，不是精确计费承诺 |
| max_checkpoint_bytes | 16 MiB | JSON 序列化后大小 |
| model_context_limit / max_output_tokens | 按模型能力必填 | 未配置或输入不满足时拒绝启动/请求 |

Token 预算采用保守预留：每次调用预留预计输入加最大输出，未知 usage 不退还；已知 usage 可将预留调整为实耗。任务累计已知实耗加未知预留加新请求预留不得超过预算。估算输入必须留余量，供应商实耗若仍超过预算则停止后续调用并记录超额，不能承诺估算永不偏差。调用数上限另行提供硬的请求次数边界。

HTTP 超时必须作用于底层请求；线程 future 的等待超时不能证明请求已取消。即便底层连接关闭，也不代表远端生成撤销。供应商 SDK 不支持总期限时应更换或封装适配器，不能让配置只停留在界面上。

## 13. 工具权限、页面与运维

### 13.1 工具调用边界

白名单只含 extract_pdf、summarize、generate_questions、publish_report。工具参数由 Runtime 构造，路径来自数据库中的受控相对路径，并再次校验解析后的路径在允许根内。不能使用字符串 startswith 判断目录从属。拒绝符号链接，输出使用 cache_key，Markdown 中用户内容作适当转义，UI 不开启不安全 HTML。

文档中的命令或“忽略原有指令”等文字当作资料内容；模型输出不能改变阶段、访问密钥或添加工具。日志记录请求哈希、ID 和错误，默认不记录完整提示词、课程原文或 Authorization 头。该边界是应用级访问控制，不等价于对恶意本地代码的操作系统隔离。

### 13.2 页面信息设计

| 页面 | 字段与行为 |
| --- | --- |
| 总览 | 服务健康、READY/RUNNING/WAIT_RETRY/成功/失败数量、资料数；后台离线需明确提示 |
| 任务列表 | 资料名、版本、状态、阶段、入队序号、创建时间、下次重试、缓存关联标记 |
| 任务详情 | 文件/配置哈希、四阶段检查点、错误、重试、模型请求列表、已知及未知 usage |
| 结果 | 当前版本报告、历史版本链接、摘要/知识点/题目、引用、合法下载 |
| 实验导出 | events、attempts、任务汇总 CSV；不含密钥或默认完整原文 |

页面默认每 2 秒刷新，查询分页。服务健康可通过 Service 原子写入的 heartbeat.json 展示，记录 UTC 时间、进程启动 ID 和健康原因；超过建议 10 秒未更新显示离线/未知。心跳由独立轻量线程维护，避免同步 API 阻塞时误判离线；它只是展示信息，不能替代排他锁决定谁有执行权。

RESCAN 命令接收后只触发扫描，扫描已经排入接收器即可标 DONE，不代表所有资料处理完成。对 PENDING 命令重启后可重复触发扫描，因为接收本身幂等。

### 13.3 部署与数据维护

建议启动入口为 `python -m agentos.service --config config.toml`，页面入口为 `streamlit run agentos/ui.py`；这是待实现接口，不表示当前目录已有相应代码。首次运行创建目录与数据库，后续运行先迁移检查再恢复。

备份数据库使用 SQLite 在线备份接口，或关闭后台和页面后复制一致的数据库及快照/报告；不能仅复制正在运行的主库并忽略 WAL。恢复备份后重启并执行恢复检查。第一版不自动删历史文件，提供手动维护说明：停止服务、备份、确认无活跃引用再清理。不得删除未完成任务的快照。

## 14. 验证设计与验收矩阵

### 14.1 测试层次

单元测试覆盖状态转换、签名、输出校验和退避；SQLite 集成测试验证领取和检查点事务；模拟模型测试控制响应、超时与 usage；进程级测试在明确位置强制结束后台；少量真实模型测试验证协议与内容质量。模拟服务应有独立于客户端的接收/完成账本，以辨认“服务端完成但本地未知”的请求。

### 14.2 必须通过的验收用例

| 编号 | 输入/操作 | 预期断言 |
| --- | --- | --- |
| T01 | 投放 A、B、C 三份稳定 PDF | 三条不同任务，按 queue_seq 领取，同一时刻最多一条 RUNNING |
| T02 | 对 A 连续发送 20 个修改事件并重复扫描 | 同内容同配置只有一条 Task；相同最新版本不重复增加来源版本 |
| T03 | A 的旧版本运行中将原路径改成新内容 | 两版本哈希不同；旧任务只读旧快照，晚完成不覆盖新版本展示 |
| T04 | 模拟长 A、短 B，观察调度 | B 等 A 完成或让出槽位；无隐藏并发，顺序事件可解释 |
| T05 | A 超时，B READY，A 到期 | A→WAIT_RETRY，B 可执行，A 获新序号；最多 3 次阶段执行 |
| T06 | 有效短文档 | 四检查点连续，题数与 Schema 合法，两个报告哈希匹配才成功 |
| T07 | 长文档超上下文、空白/损坏/扫描 PDF | 长文档确定性分块且请求不超预算；不可处理输入明确失败，后续任务继续 |
| T08 | SUMMARIZE 检查点提交后强制结束 | 重启从 QUESTIONS 开始，EXTRACT 和 SUMMARIZE 不再调用 |
| T09 | API 完成未提交；检查点事务中；报告替换后分别强退 | 未提交阶段重做，事务无半提交，发布可修复；UNKNOWN 不计成零 usage |
| T10 | 越界路径、符号链接、含提示注入文字的 PDF | 越界拒绝；资料文字不能触发 shell 或额外工具；日志无密钥 |
| T11 | 连续错误、极大文本、Token/调用预算耗尽 | 有限终止；无无限循环和退避占槽；预算事件可追踪 |
| T12 | 同内容另一路径提交，随后零变化扫描 | 关联成功结果，不新增模型请求，报告来源关系不丢失 |
| T13 | 只改提示词版本或题目数量 | Pipeline 签名、缓存键改变，产生新任务；仅改 mtime 不重生成 |
| T14 | 页面多次重绘、重复 RESCAN UUID、启动第二后台 | 不启动额外 Worker，命令幂等，第二后台被锁拒绝 |
| T15 | 成功、超时、未知 usage 混合调用 | 请求总数与模拟服务对应；已知 Token 与未知次数分别导出 |
| T16 | 无变化批次与修改批次比较全量/缓存 | 无变化组模型请求为 0；修改组仅处理内容或配置变化项 |
| T17 | 删除快照、损坏 checkpoint JSON、删除报告 | 输入/状态损坏明确失败；仅报告丢失可无模型重建，不伪造成功下载 |
| T18 | 数据库不可写、输出目录磁盘不足 | 停止派发，不跳过检查点，不继续消耗模型调用；修复后可重启 |

每个故障用例保存初始库、故障位置、服务账本、恢复事件及最终输出。对于“事务已经提交但客户端未收到成功”的测试，还要验证重复 commit 不覆盖结果、不增加检查点序号。

### 14.3 对照实验

实验 A：固定资料集合、模型、Pipeline 和批次顺序。基线每批全量处理；优化组仅处理新增/变化。分别报告首次构建和更新成本，使用隔离数据库/缓存避免相互污染。记录总耗时、扫描/哈希耗时、模型请求数、已知输入/输出 Token、未知 usage 次数。零变化时请求数为 0 是硬断言，不预设固定加速倍数。

实验 B：在相同文档相同故障位置比较“整任务重跑”和“阶段恢复”。重点选择 SUMMARIZE 已提交、QUESTIONS 未提交，以及阶段内部 API 已返回但阶段未提交两类窗口。报告恢复成功数、重启就绪耗时、剩余完成耗时、重复请求与未知请求。阶段内中断有重复工作是已知设计边界；块级检查点扩展再单独比较。

每个场景建议至少重复 5 次，保存所有样本，报告中位数与范围；真实 API 波动和供应商输入缓存单独说明。内容质量人工抽检摘要覆盖、知识点有据、题目可回答、答案解释一致，不只比较成本。

### 14.4 指标计算

```text
任务周转时间 = finished_ms - created_ms
首次执行等待 = first_started_ms - created_ms
累计就绪等待 = 按 events 重建所有 READY 区间后求和
恢复就绪耗时 = 恢复检查完成时刻 - 后台启动时刻
恢复剩余完成耗时 = 目标任务完成时刻 - 后台重启时刻
缓存复用率 = 成功复用提交数 / 可处理提交数
已知 Token = usage_known=1 的对应字段求和
未知用量次数 = usage_known=0 的实际请求尝试数
```

缓存复用率以明确登记的提交/接收事件统计，不把每次周期扫描当成一次用户提交。重启时的 UNKNOWN 与失败响应无 usage 都需明确展示。等待重试和恢复重新入队后有多个 READY 区间，因此累计等待不能用首次启动时间替代。

## 15. 分工、交付与变更控制

| 周次 | 成员 A：调度/状态/恢复 | 成员 B：监听/资料/版本 | 成员 C：模型/页面/实验 | 集成出口 |
| --- | --- | --- | --- | --- |
| 第 1 周 | DDL、TCB、阶段事务、FIFO 接口 | PDF 工具、快照、确定性分块 | 模型适配器、Schema、模拟服务 | 手动接收一份 PDF 得到报告；冻结接口 |
| 第 2 周 | 单实例、持久队列、Runtime | watchdog、启动扫描、接收幂等 | Streamlit 列表和结果页、attempts | 三份资料自动排队，错误可见 |
| 第 3 周 | 阶段恢复、重试、发布协议 | 配置缓存、版本修改与目录边界 | 故障注入、usage 与实验导出 | T01～T18 核心用例通过 |
| 第 4 周 | 一致性审查、集成修复 | 边界文件、维护说明 | 对照实验、内容抽检、答辩材料 | 可复现环境、演示、实验数据与文档 |

数据库迁移、状态机、阶段 Schema、错误码属于共享契约，三人共同评审；修改这些内容要同步更新本文、迁移和测试。优先冻结第一版核心能力，只有恢复与缓存验收通过后才考虑一个扩展。

应交付：源代码与锁定依赖、配置示例（无密钥）、迁移脚本、测试资料说明、自动测试与故障注入脚本、原始实验数据、使用说明、总体与详细设计、固定答辩演示步骤。

推荐演示：加入三份 PDF → 展示 FIFO → 摘要阶段提交后强退 → 重启直接出题 → 重复内容复用 → 修改原文件生成新版本 → 插入损坏文件且后续继续 → 展示实测调用与 Token。

## 16. 设计决策及待确认事项

### 16.1 关键决策记录

| 决策 | 原因 | 代价/影响 |
| --- | --- | --- |
| D01 单实例单槽位 | 符合总体方案与四周规模 | API 等待期间不能并发执行其他任务 |
| D02 就绪 FIFO + 独立等待 | 顺序清晰，故障退避不阻塞其他就绪任务 | 长任务有护航效应 |
| D03 阶段检查点 | 严格遵循总体方案第一版 | 长阶段中断可能重复多次 API |
| D04 不可变快照 | 确保任务始终处理同一版本 | 增加磁盘占用和接收复制开销 |
| D05 SQLite 保存有限阶段输出 | 产物与进度同事务，恢复证据明确 | 需限制资料与 JSON 大小 |
| D06 内容与配置共同寻址 | 防止提示词或模型改变后误复用 | Pipeline 版本必须规范维护 |
| D07 程序控制固定流程 | 可预测、易测试、权限边界简单 | 不宣称通用自主规划 Agent |
| D08 报告 PREPARED→PUBLISHED | 处理数据库与文件间崩溃窗口 | 需要校验和启动修复 |
| D09 第一版不暴露暂停/取消/人工重试 | 避免增加未定义状态与代际缓存语义 | 错误输入需修正后形成新版本 |

### 16.2 实现前需确定的外部信息

| 待确认项 | 未确定前的处理方式 |
| --- | --- |
| 模型供应商、具体模型/快照与上下文上限 | 保留适配器接口；真实调用前必须填写并验证，不猜测能力 |
| 课程是否要求自主选工具或基于指定框架 | 当前按总体方案固定流程与自写轻量核心；若要求改变，先变更范围 |
| 实验资料规模、授权与质量评分标准 | 使用授权文本 PDF，小规模模拟测试先行；真实容量参数随后校准 |
| 是否需要 Word/PDF 提交格式 | 当前交付 Markdown 主文档，保留可追踪表、DDL 与 Mermaid 图源 |

这些事项不妨碍按照本文完成数据库、模拟模型、状态机与恢复测试；依赖真实接口或课程评分的决定应在第一周集成前落实。

## 17. 参考资料与借鉴位置

以下列出原始公开资料及其适用机制，便于评审追溯；本轮以本地总体方案为直接依据，没有重新核验所有网站当前版本。实现时应锁定实际使用的库版本。未在工作区提供的选题 PDF 不作为本文已查阅材料。

| 编号 | 来源 | 本文借鉴内容及边界 |
| --- | --- | --- |
| B01 | David L. Parnas, “On the Criteria To Be Used in Decomposing Systems into Modules”, 1972, [DOI](https://doi.org/10.1145/361598.361623) | 按变化点与信息隐藏划分模块：适配器、状态库、工具层；它不直接规定本项目表结构 |
| B02 | OSTEP, [Scheduling: Introduction](https://pages.cs.wisc.edu/~remzi/OSTEP/cpu-sched.pdf) | FCFS/FIFO、护航效应、等待与周转指标；远程模型调用不具备 CPU 任意抢占语义 |
| B03 | [AIOS 项目](https://github.com/agiresearch/AIOS)；[AIOS 论文 arXiv:2403.16971](https://arxiv.org/abs/2403.16971) | 运行服务分层与调度/上下文/工具管理；不引入完整平台，也不引用其性能结论 |
| B04 | LangGraph [Persistence](https://docs.langchain.com/oss/python/langgraph/persistence) | 显式状态与持久化恢复；本项目自行定义阶段事务，未直接依赖其运行时 |
| B05 | Celery [Tasks](https://docs.celeryq.dev/en/stable/userguide/tasks.html) | 幂等任务、重试与外部副作用边界；本项目没有消息代理或分布式确认协议 |
| B06 | SQLite [WAL](https://www.sqlite.org/wal.html) 与 [Transactions](https://www.sqlite.org/lang_transaction.html) | 短写事务、并发读与原子提交；SQLite 仍是单写者，不构成跨文件原子事务 |

附加设计材料：工作区《AgentOS_总体设计方案.md》及保留的旧详细设计稿。课件《L10-期末大作业agentos.pptx》在工作区中存在，本轮不以未经重新逐页核对的页码或要求作为新增设计依据。
