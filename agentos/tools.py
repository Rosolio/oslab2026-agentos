"""工具运行层：统一封装文档读取、模型调用与结果写入。

工具调用记录运行日志，并支持超时、重试、输入版本校验和故障注入。
"""

import multiprocessing
import os
import signal
import tempfile
import time

from . import config
from .pdf import ExtractError, extract_text, hash_file


class ToolError(Exception):
    pass


class RetryableToolError(ToolError):
    """模型暂时不可用，允许调度器稍后重新执行当前任务。"""


class ToolTimeout(ToolError):
    pass


def _model_worker(connection, model, system: str, user: str):
    try:
        connection.send((True, model.complete(system, user)))
    except BaseException as exc:  # noqa: BLE001 - 将工作进程错误传回调度进程
        try:
            connection.send((False, type(exc).__name__, str(exc)))
        except (BrokenPipeError, EOFError, OSError):
            pass
    finally:
        connection.close()


def _stop_worker(process):
    if process.is_alive():
        process.terminate()
        process.join(timeout=0.2)
    if process.is_alive():
        process.kill()
        process.join()


def _run_with_timeout(model, system: str, user: str, timeout: float):
    if timeout <= 0:
        raise ValueError("模型调用超时必须大于 0 秒")

    deadline = time.monotonic() + timeout
    context = multiprocessing.get_context("spawn")
    receiver, sender = context.Pipe(duplex=False)
    process = context.Process(
        target=_model_worker,
        args=(sender, model, system, user),
        daemon=True,
    )
    try:
        process.start()
    except Exception as exc:
        receiver.close()
        sender.close()
        raise ToolError(f"无法启动模型隔离进程：{exc}") from exc
    sender.close()

    try:
        remaining = max(0.0, deadline - time.monotonic())
        if not receiver.poll(remaining):
            _stop_worker(process)
            raise ToolTimeout(f"工具调用超过 {timeout:g}s，已终止隔离进程")
        try:
            response = receiver.recv()
        except EOFError as exc:
            raise ToolError("模型隔离进程意外退出，没有返回结果") from exc
        process.join(timeout=1)
        if process.is_alive():
            _stop_worker(process)
        if response[0]:
            return response[1]
        raise ToolError(f"{response[1]}: {response[2]}")
    finally:
        receiver.close()
        _stop_worker(process)
        process.join()


class ToolRuntime:
    def __init__(self, store, model, timeout: float = None, max_retries: int = None):
        self.store = store
        self.model = model
        self.timeout = config.MODEL_TIMEOUT if timeout is None else timeout
        retries = config.MAX_RETRIES if max_retries is None else max_retries
        self.max_retries = max(1, retries)
        self.successful_calls = 0
        self._attempts = 0

    # ---------- 文档读取 ----------
    def read_document(self, task) -> str:
        """只读取已登记任务的文件，并确认处理期间文件版本未变化。"""
        task_path = os.path.realpath(task["path"])
        if not os.path.isfile(task_path):
            raise ToolError(f"文件不存在: {task_path}")
        expected_hash = task["content_hash"]
        if hash_file(task_path) != expected_hash:
            raise ToolError("文档自提交后已发生变化，请重新提交当前版本")
        try:
            text = extract_text(task_path)
        except ExtractError as exc:
            raise ToolError(str(exc)) from exc
        if hash_file(task_path) != expected_hash:
            raise ToolError("读取期间文档内容发生变化，任务已停止，请重新提交")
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
                    self.model, system, user, self.timeout
                )
                if not isinstance(result, str) or not result.strip():
                    raise ToolError("模型返回了空结果")
            except Exception as exc:  # noqa: BLE001 - 模型错误按暂时性故障处理
                last_error = exc
                self.store.add_event(
                    task_id,
                    f"模型调用失败（{label}，第 {attempt}/{self.max_retries} 次）：{exc}",
                    level="warn",
                )
                task = self.store.get_task(task_id)
                retry_count = int(task["retry_count"]) if task else 0
                self.store.update_task(task_id, retry_count=retry_count + 1)
                if attempt < self.max_retries:
                    time.sleep(0.2)
                continue
            self.successful_calls += 1
            self.store.add_event(
                task_id, f"模型调用成功（{label}，第 {attempt} 次）", kind="model_call"
            )
            return result
        raise RetryableToolError(f"模型调用失败且本轮重试耗尽：{last_error}")

    def check_crash(self):
        """故障注入：第 N 次成功调用且结果已持久化后，强制杀死进程。"""
        crash_after = int(os.environ.get("AGENTOS_CRASH_AFTER_CALLS", "0") or 0)
        if crash_after and self.successful_calls == crash_after:
            os.kill(os.getpid(), signal.SIGKILL)

    def check_crash_before_chunk_commit(self):
        """故障注入：模型返回后、分块结果事务提交前强制杀死进程。"""
        crash_before = int(
            os.environ.get("AGENTOS_CRASH_BEFORE_CHUNK_COMMIT", "0") or 0
        )
        if crash_before and self.successful_calls == crash_before:
            os.kill(os.getpid(), signal.SIGKILL)

    # ---------- 结果写入 ----------
    def write_report(self, task_id: int, path: str, content: str):
        """先写临时文件再原子替换，避免崩溃产生半截报告。"""
        directory = os.path.dirname(os.path.abspath(path))
        os.makedirs(directory, exist_ok=True)
        fd, tmp_path = tempfile.mkstemp(
            dir=directory, prefix=".tmp_report_", suffix=".md"
        )
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as file:
                file.write(content)
                file.flush()
                os.fsync(file.fileno())
            os.replace(tmp_path, path)
        except BaseException:
            if os.path.exists(tmp_path):
                os.unlink(tmp_path)
            raise
        self.store.add_event(task_id, f"报告已原子写入: {path}")
