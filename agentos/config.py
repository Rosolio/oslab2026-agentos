"""全局配置：全部可通过环境变量覆盖，方便实验与演示。"""

import os

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

DB_PATH = os.environ.get("AGENTOS_DB", os.path.join(ROOT, "agentos.db"))
WORK_DIR = os.environ.get("AGENTOS_WORK", os.path.join(ROOT, "workspace"))

# 单次模型调用超时（秒）与每个分块的最大重试次数
MODEL_TIMEOUT = float(os.environ.get("AGENTOS_TIMEOUT", "20"))
MAX_RETRIES = int(os.environ.get("AGENTOS_RETRIES", "3"))

# 模型调用全部失败后，任务进入延迟重试队列的最大次数
MAX_TASK_RETRIES = int(os.environ.get("AGENTOS_TASK_RETRIES", "3"))
RETRY_BACKOFF_SECONDS = float(os.environ.get("AGENTOS_RETRY_BACKOFF", "2"))
RETRY_MAX_BACKOFF_SECONDS = float(os.environ.get("AGENTOS_RETRY_MAX_BACKOFF", "60"))

# 文本分块大小（字符数）
CHUNK_SIZE = int(os.environ.get("AGENTOS_CHUNK_SIZE", "600"))

# 新任务的持久化预算。在线 Token 包含输入和输出，本地模式不扣 Token。
CONCURRENCY = max(1, int(os.getenv("AGENTOS_CONCURRENCY", "3")))
CALL_LIMIT = max(0, int(os.getenv("AGENTOS_CALL_LIMIT", "100")))
TIME_LIMIT = max(0, int(os.getenv("AGENTOS_TIME_LIMIT", "600")))
TOKEN_LIMIT = max(0, int(os.getenv("AGENTOS_TOKEN_LIMIT", "200000")))
OUTPUT_LIMIT = 1024
