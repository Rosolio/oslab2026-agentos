"""工具运行层：统一封装文档读取、模型调用与结果写入。

所有工具调用都会记录到运行日志，并支持超时、重试与故障注入。
"""

import os
import signal
import tempfile
import threading
import time

from . import config
from .pdf import ExtractError, extract_text


class ToolError(Exception):
    pass


class ToolTimeout(ToolError):
    pass


def _run_with_timeout(fn, timeout: float):
    box = {}

    def worker():
        try:
            box["value"] = fn()
        except BaseException as exc:  # noqa: BLE001 - 原样传给调用方
            box["error"] = exc

    thread = threading.Thread(target=worker, daemon=True)
    thread.start()
    thread.join(timeout)
    if thread.is_alive():
        raise ToolTimeout(f"工具调用超过 {timeout:g}s 未返回")
    if "error" in box:
        raise box["error"]
    return box.get("value")


class ToolRuntime:
    def __init__(self, store, model, timeout: float = None, max_retries: int = None):
        self.store = store
        self.model = model
        self.timeout = config.MODEL_TIMEOUT if timeout is None else timeout
        self.max_retries = config.MAX_RETRIES if max_retries is None else max_retries
        self.successful_calls = 0
        self._attempts = 0

    # ---------- 文档读取 ----------
    def read_document(self, task) -> str:
        """只允许读取已登记任务的文件，避免任意路径访问。"""
        task_path = os.path.realpath(task["path"])
        if not os.path.isfile(task_path):
            raise ToolError(f"文件不存在: {task_path}")
        try:
            text = extract_text(task_path)
        except ExtractError as exc:
            raise ToolError(str(exc)) from exc
        if not text.strip():
            raise ToolError("文档内容为空")
        self.store.add_event(task["id"], f"读取文档成功，共 {len(text)} 字符")
        return text

    # ---------- 模型调用 ----------
    def _inject_failure(self) -> bool:
        limit = int(os.environ.get("AGENTOS_INJECT_FAILURES", "0") or 0)
        return limit > 0 and self._attempts <= limit

    def call_model(self, task_id: int, system: str, user: str, label: str = "") -> str:
        last_error = None
        for attempt in range(1, self.max_retries + 1):
            self._attempts += 1
            try:
                if self._inject_failure():
                    raise ToolError("注入的模型故障")
                result = _run_with_timeout(
                    lambda: self.model.complete(system, user), self.timeout
                )
            except Exception as exc:  # noqa: BLE001 - 统一按可重试错误处理
                last_error = exc
                self.store.add_event(
                    task_id,
                    f"模型调用失败（{label}，第 {attempt}/{self.max_retries} 次）：{exc}",
                    level="warn",
                )
                self.store.update_task(task_id, retry_count=self._retry_count(task_id) + 1)
                if attempt < self.max_retries:
                    time.sleep(0.2)
                continue
            self.successful_calls += 1
            self.store.add_event(
                task_id, f"模型调用成功（{label}，第 {attempt} 次）", kind="model_call"
            )
            return result
        raise ToolError(f"模型调用失败且重试耗尽：{last_error}")

    def _retry_count(self, task_id: int) -> int:
        task = self.store.get_task(task_id)
        return int(task["retry_count"]) if task else 0

    def check_crash(self):
        """故障注入：第 N 次成功调用且结果已持久化后，强制杀死进程。"""
        crash_after = int(os.environ.get("AGENTOS_CRASH_AFTER_CALLS", "0") or 0)
        if crash_after and self.successful_calls == crash_after:
            os.kill(os.getpid(), signal.SIGKILL)

    # ---------- 结果写入 ----------
    def write_report(self, task_id: int, path: str, content: str):
        """先写临时文件再原子替换，避免崩溃产生半截报告。"""
        directory = os.path.dirname(os.path.abspath(path))
        os.makedirs(directory, exist_ok=True)
        fd, tmp_path = tempfile.mkstemp(dir=directory, prefix=".tmp_report_", suffix=".md")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(content)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp_path, path)
        except BaseException:
            if os.path.exists(tmp_path):
                os.unlink(tmp_path)
            raise
        self.store.add_event(task_id, f"报告已原子写入: {path}")
