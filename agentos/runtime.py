"""Agent Runtime：每个执行时间片最多处理一个文本块结果。"""

import os
import re
from datetime import datetime, timedelta, timezone

from . import config
from .reports import publish
from .model import (
    DeepSeekAuthError, DeepSeekSession, LocalModel, SYSTEM_QUESTIONS, SYSTEM_SUMMARY,
)
from .tools import RetryableToolError, ToolError, ToolTimeout


def split_chunks(text: str, size: int):
    text = re.sub(r"\s+", " ", text).strip()
    if not text:
        return []
    pieces = [piece.strip() for piece in re.split(r"(?<=[.!?。！？])\s+", text) if piece.strip()]
    chunks, current = [], ""
    size = max(1, size)
    for piece in (p[i:i + size] for p in pieces for i in range(0, len(p), size)):
        if current and len(current) + len(piece) + 1 > size:
            chunks.append(current.strip())
            current = piece
        else:
            current = (current + " " + piece).strip()
    if current:
        chunks.append(current.strip())
    return chunks


class AgentRuntime:
    def __init__(self, store, tools):
        self.store = store
        self.tools = tools

    def dispatch(self, task, pool):
        tid = task["id"]
        self.store.add_event(tid, f"任务获得执行时间片：{task['title']}（阶段 {task['stage']}）")
        try:
            if task["stage"] == "extract":
                if not self.store.get_chunks(tid):
                    with self.store.measure(tid, "read"):
                        text = self.tools.read_document(task)
                    with self.store.measure(tid, "split"):
                        chunks = split_chunks(text, config.CHUNK_SIZE)
                        if not chunks:
                            raise ToolError("文档没有可处理的文本")
                        self.store.replace_chunks(tid, chunks)
                with self.store.atomic():
                    n = self.store.chunk_progress(tid)["total"]
                    self.store.checkpoint(tid, "extract", {"chunks": n})
                    self.store.add_event(tid, f"文本已切分为 {n} 块")
                    self.store.update_task(tid, stage="summarize")
            task = self.store.get_task(tid)
            chunks = self.store.get_chunks(tid)
            for stage, kind, prompt in (("summarize", "summary", SYSTEM_SUMMARY),
                                        ("questions", "questions", SYSTEM_QUESTIONS)):
                chunk = next((c for c in chunks if c[kind] is None), None)
                if chunk is not None:
                    self.store.update_task(tid, stage=stage)
                    return self._submit(task, chunk, kind, prompt, pool)
            if not chunks:
                raise ToolError("没有已保存的文本块")
            self.store.update_task(tid, stage="write")
            publish(self.store, task, self._build_report(task, chunks))
        except Exception as exc:
            with self.store.atomic():
                for op in self.store.operations(tid):
                    if op["status"] == "pending":
                        self.store.finish(op["id"], "failed", str(exc))
                self._fail(tid, exc)
        return None

    def _submit(self, task, chunk, kind, prompt, pool):
        tid = task["id"]
        model = LocalModel() if task["force_local"] else self.tools.model
        online = not isinstance(model, LocalModel)
        name = type(model).__name__
        if isinstance(model, DeepSeekSession):
            name = model.name
            model = model.current()
        elif online:
            name += "/" + str(getattr(model, "model_id", "default"))
        grant = task["content_hash"] + "|" + name
        if online and (grant != task["grant_key"] or model is None):
            p = self.store.chunk_progress(tid)
            count = 2 * p["total"] - p["summarized"] - p["questioned"]
            self.store.pause(tid, "approval",
                             f"将向 {name} 发送 {task['path']} 的文本（SHA256 {task['content_hash'][:12]}，"
                             f"共 {p['total']} 块，预计剩余 {count} 次，重试另计），可能产生费用。",
                             model=name, expected=grant)
            return None

        reserve = 0
        if online:
            reserve = len((prompt + chunk["text"]).encode()) + config.OUTPUT_LIMIT + 64
        remaining = task["time_limit"] - task["elapsed"]
        if task["calls"] >= task["call_limit"] or remaining <= 0 or (
                reserve and task["tokens"] + reserve > task["token_limit"]):
            missing = []
            if task["calls"] >= task["call_limit"]:
                missing.append("至少 1 次调用")
            if remaining <= 0:
                missing.append(f"至少 {int(-remaining) + 1} 秒执行时间")
            if reserve and task["tokens"] + reserve > task["token_limit"]:
                deficit = task["tokens"] + reserve - task["token_limit"]
                missing.append(f"至少 {deficit} 个在线 Token")
            self.store.pause(tid, "budget_wait", "预算不足，请追加" + "、".join(missing) + "。")
            return None
        timeout = min(self.tools.timeout, remaining)
        self.tools._attempts += 1
        inject = self.tools._attempts <= int(os.getenv("AGENTOS_INJECT_FAILURES", "0") or 0)
        with self.store.atomic():
            oid = self.store.start(tid, kind, idx=chunk["idx"], model=name, expected=grant,
                                   reserved=reserve, deadline=timeout)
            self.store.conn.execute("UPDATE tasks SET calls=calls+1 WHERE id=?", (tid,))
            self.store.update_task(tid, status="blocked")
            self.store.add_event(tid, f"操作 #{oid} {name} {kind} 第 {chunk['idx']+1} 块，阻塞等待模型",
                                 kind="block")
        return pool.submit(self.tools.request, model, prompt, chunk["text"], timeout, inject), oid

    def wake(self, oid, response):
        result, usage, error, seconds = response
        op = self.store.operation(oid)
        tid = op["task_id"]
        task = self.store.get_task(tid)
        measured = (0, 0, "")
        if op["reserved"] and usage and len(usage) == 2 and all(
                isinstance(n, int) and n >= 0 for n in usage):
            measured = (*usage, "api")
        with self.store.atomic():
            if error:
                status = "timeout" if isinstance(error, ToolTimeout) else "failed"
                reason = str(error)
                if isinstance(error, DeepSeekAuthError) and isinstance(self.tools.model, DeepSeekSession):
                    self.tools.model.clear()
                    reason = "DeepSeek 拒绝了当前密钥。请重新验证，或改用本地。"
                    self.store.finish(oid, "denied", reason, seconds, (0, 0, "denied"))
                    self.store.update_task(tid, retry_count=task["retry_count"] + 1)
                    self.store.pause(tid, "approval", reason, model=op["model"],
                                     expected=op["expected"], idx=op["idx"])
                    return
                if op["reserved"] and not isinstance(error, RetryableToolError):
                    # 在线异常可能包含供应商返回的敏感内容，避免写入数据库。
                    reason = f"在线调用异常（{type(error).__name__}），服务端结果未知"
                    status = "timeout" if isinstance(error, ToolTimeout) else "unknown"
                self.store.finish(oid, status, reason, seconds, measured)
                self.store.update_task(tid, retry_count=task["retry_count"] + 1)
                self.store.add_event(tid, f"操作 #{oid} 失败：{reason}", level="warn")
                if op["reserved"] and not isinstance(error, RetryableToolError):
                    self.store.pause(tid, "uncertain",
                                     f"{reason}。操作 #{oid} {op['model']} 可能已计费，批准将重发该块。",
                                     model=op["model"], expected=op["expected"], idx=op["idx"])
                elif task["elapsed"] + seconds >= task["time_limit"]:
                    self.store.pause(tid, "budget_wait", "已达到执行时间预算，请追加秒数后继续。")
                else:
                    self._retry(task, reason)
                return
            self.tools.successful_calls += 1
            self.tools.check_crash_before_chunk_commit()
            self.store.finish(oid, elapsed=seconds, usage=measured)
            self.store.update_task(tid, attempt=0)
            self.store.add_event(tid, f"操作 #{oid} 模型调用成功", kind="model_call")
            self.store.save_chunk_result(tid, op["idx"], op["kind"], result)
        self.tools.check_crash()

    def _retry(self, task, reason):
        tid = task["id"]
        attempt = task["attempt"] + 1
        if attempt < self.tools.max_retries:
            self.store.enqueue(tid, attempt=attempt)
            return
        rounds = task["retry_round"]
        if rounds >= config.MAX_TASK_RETRIES:
            self._fail(tid, reason)
            return
        delay = min(max(0, config.RETRY_BACKOFF_SECONDS) * 2 ** rounds,
                    max(0, config.RETRY_MAX_BACKOFF_SECONDS))
        due = (datetime.now(timezone.utc) + timedelta(seconds=delay)).isoformat(timespec="seconds")
        self.store.update_task(tid, status="retry_wait", retry_round=rounds+1,
                               retry_at=due, error=reason, attempt=0)
        self.store.add_event(tid, f"等待第 {rounds+1} 轮重试，计划于 {due} 唤醒", kind="retry")

    def _fail(self, tid, error):
        self.store.update_task(tid, status="failed", retry_at=None, error=str(error))
        self.store.add_event(tid, f"任务失败：{error}", level="error")

    def _build_report(self, task, chunks) -> str:
        lines = [
            "# 课程资料整理报告",
            "",
            f"- 原始文件：{task['path']}",
            f"- 内容哈希：{task['content_hash'][:16]}…",
            f"- 分块数量：{len(chunks)}",
            "",
            "## 知识点摘要",
            "",
        ]
        for index, chunk in enumerate(chunks, 1):
            lines += [
                f"### 第 {index} 块",
                "",
                chunk["summary"] or "（无）",
                "",
            ]
        lines += ["## 复习题", ""]
        for index, chunk in enumerate(chunks, 1):
            lines += [
                f"### 第 {index} 块",
                "",
                chunk["questions"] or "（无）",
                "",
            ]
        return "\n".join(lines)
