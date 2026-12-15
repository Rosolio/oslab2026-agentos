"""Agent Runtime：每个执行时间片最多处理一个文本块结果。"""

import os
import re
from datetime import datetime, timedelta, timezone

from . import config
from .model import SYSTEM_QUESTIONS, SYSTEM_SUMMARY
from .tools import RetryableToolError, ToolError


def split_chunks(text: str, size: int):
    text = re.sub(r"\s+", " ", text).strip()
    if not text:
        return []
    pieces = [piece.strip() for piece in re.split(r"(?<=[.!?。！？])\s+", text) if piece.strip()]
    chunks, current = [], ""
    for piece in pieces:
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

    def run(self, task) -> dict:
        task_id = task["id"]
        self.store.update_task(task_id, status="running", retry_at=None)
        self.store.add_event(
            task_id, f"任务获得执行时间片：{task['title']}（阶段 {task['stage']}）"
        )

        try:
            for _ in range(config.MAX_STEPS):
                task = self.store.get_task(task_id)
                if task["status"] != "running":
                    return task
                stage = task["stage"]
                if stage == "extract":
                    self._extract(task)
                elif stage == "summarize":
                    if self._summarize_one(task):
                        return self.store.get_task(task_id)
                elif stage == "questions":
                    if self._questions_one(task):
                        return self.store.get_task(task_id)
                elif stage == "write":
                    self._write(task)
                elif stage == "done":
                    self.store.update_task(task_id, status="done")
                    return self.store.get_task(task_id)
                else:
                    raise ToolError(f"未知任务阶段: {stage}")
            raise ToolError(f"超过最大步数 {config.MAX_STEPS}")
        except RetryableToolError as exc:
            current = self.store.get_task(task_id)
            retry_round = int(current["retry_round"])
            if retry_round < config.MAX_TASK_RETRIES:
                retry_round += 1
                base_delay = max(0.0, config.RETRY_BACKOFF_SECONDS)
                max_delay = max(base_delay, config.RETRY_MAX_BACKOFF_SECONDS)
                delay = min(base_delay * (2 ** (retry_round - 1)), max_delay)
                retry_at = (
                    datetime.now(timezone.utc) + timedelta(seconds=delay)
                ).isoformat(timespec="seconds")
                self.store.update_task(
                    task_id,
                    status="retry_wait",
                    retry_round=retry_round,
                    retry_at=retry_at,
                    error=str(exc),
                )
                self.store.add_event(
                    task_id,
                    f"模型暂时失败，进入等待重试队列（{retry_round}/"
                    f"{config.MAX_TASK_RETRIES}），计划于 {retry_at} 后重试",
                    kind="retry",
                    level="warn",
                )
            else:
                self._fail(task_id, exc)
            return self.store.get_task(task_id)
        except Exception as exc:  # noqa: BLE001 - 单任务失败不应影响队列
            self._fail(task_id, exc)
            return self.store.get_task(task_id)

    def _fail(self, task_id: int, error: Exception):
        self.store.update_task(
            task_id, status="failed", retry_at=None, error=str(error)
        )
        self.store.add_event(task_id, f"任务失败：{error}", level="error")

    # ---------- 各阶段 ----------
    def _extract(self, task):
        task_id = task["id"]
        if not self.store.get_chunks(task_id):
            text = self.tools.read_document(task)
            chunks = split_chunks(text, config.CHUNK_SIZE)
            if not chunks:
                raise ToolError("文档没有可处理的文本")
            self.store.replace_chunks(task_id, chunks)
            self.store.add_event(task_id, f"文本已切分为 {len(chunks)} 个分块")
        self.store.update_task(task_id, stage="summarize")
        self.store.checkpoint(
            task_id, "extract", {"chunks": len(self.store.get_chunks(task_id))}
        )

    def _summarize_one(self, task):
        task_id = task["id"]
        for chunk in self.store.get_chunks(task_id):
            if chunk["summary"]:
                continue
            summary = self.tools.call_model(
                task_id,
                SYSTEM_SUMMARY,
                chunk["text"],
                label=f"摘要/第{chunk['idx'] + 1}块",
            )
            self.tools.check_crash_before_chunk_commit()
            self.store.save_chunk_result(task_id, chunk["idx"], "summary", summary)
            self.tools.check_crash()
            return True
        self.store.update_task(task_id, stage="questions", status="running")
        self.store.add_event(task_id, "所有分块摘要完成")
        return False

    def _questions_one(self, task):
        task_id = task["id"]
        for chunk in self.store.get_chunks(task_id):
            if chunk["questions"]:
                continue
            questions = self.tools.call_model(
                task_id,
                SYSTEM_QUESTIONS,
                chunk["text"],
                label=f"复习题/第{chunk['idx'] + 1}块",
            )
            self.tools.check_crash_before_chunk_commit()
            self.store.save_chunk_result(task_id, chunk["idx"], "questions", questions)
            self.tools.check_crash()
            return True
        self.store.update_task(task_id, stage="write", status="running")
        self.store.add_event(task_id, "所有分块复习题完成")
        return False

    def _write(self, task):
        task_id = task["id"]
        chunks = self.store.get_chunks(task_id)
        report = self._build_report(task, chunks)
        filename = f"{task_id:03d}_report.md"
        path = os.path.join(config.WORK_DIR, filename)
        self.tools.write_report(task_id, path, report)
        self.store.set_result(task_id, path)
        self.store.update_task(
            task_id, stage="done", status="done", error=None, retry_at=None
        )
        self.store.checkpoint(task_id, "done", {"result": path})
        self.store.add_event(task_id, "任务完成")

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
