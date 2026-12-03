"""Agent Runtime：按任务状态机驱动“提取 - 摘要 - 出题 - 保存”。

每个阶段完成后写入 SQLite 检查点；重启后从任务当前 stage 继续，
已完成的文本分块不会重复调用模型。
"""

import os
import re

from . import config
from .model import SYSTEM_QUESTIONS, SYSTEM_SUMMARY
from .tools import ToolError


def split_chunks(text: str, size: int):
    text = re.sub(r"\s+", " ", text).strip()
    if not text:
        return []
    pieces = [p.strip() for p in re.split(r"(?<=[.!?。！？])\s+", text) if p.strip()]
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
        self.store.update_task(task_id, status="running")
        self.store.add_event(task_id, f"开始执行任务：{task['title']}（阶段 {task['stage']}）")

        try:
            for _ in range(config.MAX_STEPS):
                task = self.store.get_task(task_id)
                if task["status"] != "running":
                    return task
                stage = task["stage"]
                if stage == "extract":
                    self._extract(task)
                elif stage == "summarize":
                    self._summarize(task)
                elif stage == "questions":
                    self._questions(task)
                elif stage == "write":
                    self._write(task)
                elif stage == "done":
                    self.store.update_task(task_id, status="done")
                    return self.store.get_task(task_id)
                else:
                    raise ToolError(f"未知任务阶段: {stage}")
            raise ToolError(f"超过最大步数 {config.MAX_STEPS}")
        except Exception as exc:  # noqa: BLE001 - 单任务失败不应影响队列
            self.store.update_task(
                task_id, status="failed", error=str(exc)
            )
            self.store.add_event(task_id, f"任务失败：{exc}", level="error")
            return self.store.get_task(task_id)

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
        self.store.checkpoint(task_id, "extract", {"chunks": len(self.store.get_chunks(task_id))})

    def _summarize(self, task):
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
            self.store.set_chunk_summary(task_id, chunk["idx"], summary)
            self.store.checkpoint(task_id, "summarize", {"chunk": chunk["idx"]})
            self.tools.check_crash()
        self.store.update_task(task_id, stage="questions")
        self.store.add_event(task_id, "所有分块摘要完成")

    def _questions(self, task):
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
            self.store.set_chunk_questions(task_id, chunk["idx"], questions)
            self.store.checkpoint(task_id, "questions", {"chunk": chunk["idx"]})
            self.tools.check_crash()
        self.store.update_task(task_id, stage="write")
        self.store.add_event(task_id, "所有分块复习题完成")

    def _write(self, task):
        task_id = task["id"]
        chunks = self.store.get_chunks(task_id)
        report = self._build_report(task, chunks)
        filename = f"{task_id:03d}_report.md"
        path = os.path.join(config.WORK_DIR, filename)
        self.tools.write_report(task_id, path, report)
        self.store.set_result(task_id, path)
        self.store.update_task(task_id, stage="done", status="done", error=None)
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
        for i, chunk in enumerate(chunks, 1):
            lines += [f"### 第 {i} 块", "", chunk["summary"] or "（无）", ""]
        lines += ["## 复习题", ""]
        for i, chunk in enumerate(chunks, 1):
            lines += [f"### 第 {i} 块", "", chunk["questions"] or "（无）", ""]
        return "\n".join(lines)
