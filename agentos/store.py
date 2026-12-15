"""SQLite 持久化状态库：任务、文本分块、检查点与运行日志。"""

import json
import os
import sqlite3
from datetime import datetime, timezone


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


SCHEMA = """
CREATE TABLE IF NOT EXISTS tasks (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    path         TEXT NOT NULL,
    title        TEXT NOT NULL,
    content_hash TEXT NOT NULL UNIQUE,
    status       TEXT NOT NULL DEFAULT 'queued',
    stage        TEXT NOT NULL DEFAULT 'extract',
    retry_count  INTEGER NOT NULL DEFAULT 0,
    retry_round  INTEGER NOT NULL DEFAULT 0,
    retry_at     TEXT,
    queue_order  INTEGER NOT NULL DEFAULT 0,
    error        TEXT,
    result_path  TEXT,
    created_at   TEXT NOT NULL,
    updated_at   TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS chunks (
    task_id   INTEGER NOT NULL,
    idx       INTEGER NOT NULL,
    text      TEXT NOT NULL,
    summary   TEXT,
    questions TEXT,
    PRIMARY KEY (task_id, idx)
);

CREATE TABLE IF NOT EXISTS checkpoints (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id    INTEGER NOT NULL,
    stage      TEXT NOT NULL,
    payload    TEXT,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS events (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id    INTEGER,
    kind       TEXT NOT NULL DEFAULT 'log',
    level      TEXT NOT NULL DEFAULT 'info',
    message    TEXT NOT NULL,
    created_at TEXT NOT NULL
);
"""

TASK_FIELDS = {
    "status",
    "stage",
    "retry_count",
    "retry_round",
    "retry_at",
    "queue_order",
    "error",
    "result_path",
    "title",
    "path",
}


class Store:
    def __init__(self, db_path: str):
        self.db_path = db_path
        parent = os.path.dirname(os.path.abspath(db_path))
        if parent:
            os.makedirs(parent, exist_ok=True)
        self.conn = sqlite3.connect(db_path)
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript(SCHEMA)
        self._migrate_tasks()
        self.conn.commit()

    def close(self):
        self.conn.close()

    def _migrate_tasks(self):
        columns = {
            row["name"] for row in self.conn.execute("PRAGMA table_info(tasks)")
        }
        migrations = (
            ("retry_round", "INTEGER NOT NULL DEFAULT 0"),
            ("retry_at", "TEXT"),
            ("queue_order", "INTEGER NOT NULL DEFAULT 0"),
        )
        for name, definition in migrations:
            if name not in columns:
                self.conn.execute(f"ALTER TABLE tasks ADD COLUMN {name} {definition}")
        self.conn.execute("UPDATE tasks SET queue_order = id WHERE queue_order = 0")

    def _next_queue_order(self) -> int:
        row = self.conn.execute(
            "SELECT COALESCE(MAX(queue_order), 0) + 1 FROM tasks"
        ).fetchone()
        return int(row[0])

    # ---------- 任务 ----------
    def add_task(self, path: str, title: str, content_hash: str):
        """返回 (task, created)。相同内容哈希只建立一个任务。"""
        ts = now()
        try:
            self.conn.execute("BEGIN IMMEDIATE")
            cur = self.conn.execute(
                "INSERT INTO tasks(path, title, content_hash, created_at, updated_at)"
                " VALUES (?, ?, ?, ?, ?)",
                (path, title, content_hash, ts, ts),
            )
            task_id = cur.lastrowid
            self.conn.execute(
                "UPDATE tasks SET queue_order = ? WHERE id = ?",
                (self._next_queue_order(), task_id),
            )
            self.conn.commit()
            return self.get_task(task_id), True
        except sqlite3.IntegrityError:
            self.conn.rollback()
            row = self.conn.execute(
                "SELECT * FROM tasks WHERE content_hash = ?", (content_hash,)
            ).fetchone()
            if row is None:
                raise
            return dict(row), False
        except Exception:
            self.conn.rollback()
            raise

    def get_task(self, task_id: int):
        row = self.conn.execute("SELECT * FROM tasks WHERE id = ?", (task_id,)).fetchone()
        return dict(row) if row else None

    def delete_task(self, task_id: int):
        """删除任务及其记录，运行中的任务必须先停止。"""
        try:
            self.conn.execute("BEGIN IMMEDIATE")
            row = self.conn.execute(
                "SELECT * FROM tasks WHERE id = ?", (task_id,)
            ).fetchone()
            if row is None:
                self.conn.rollback()
                return None
            task = dict(row)
            if task["status"] == "running":
                raise ValueError("运行中的任务不能删除")

            for table in ("chunks", "checkpoints", "events"):
                self.conn.execute(
                    f"DELETE FROM {table} WHERE task_id = ?", (task_id,)
                )
            self.conn.execute("DELETE FROM tasks WHERE id = ?", (task_id,))
            self.conn.commit()
            return task
        except Exception:
            self.conn.rollback()
            raise

    def list_tasks(self):
        rows = self.conn.execute("SELECT * FROM tasks ORDER BY id").fetchall()
        return [dict(row) for row in rows]

    def update_task(self, task_id: int, **fields):
        fields = {key: value for key, value in fields.items() if key in TASK_FIELDS}
        if not fields:
            return
        fields["updated_at"] = now()
        assignments = ", ".join(f"{key} = ?" for key in fields)
        self.conn.execute(
            f"UPDATE tasks SET {assignments} WHERE id = ?",
            (*fields.values(), task_id),
        )
        self.conn.commit()

    def next_queued(self):
        row = self.conn.execute(
            "SELECT * FROM tasks WHERE status = 'queued' ORDER BY queue_order, id LIMIT 1"
        ).fetchone()
        return dict(row) if row else None

    def save_chunk_result(self, task_id: int, idx: int, result_kind: str, value: str):
        """原子保存分块结果、完成检查点，并把任务排到就绪队列尾部。"""
        columns = {"summary": "summary", "questions": "questions"}
        if result_kind not in columns:
            raise ValueError(f"未知分块结果类型: {result_kind}")
        column = columns[result_kind]
        ts = now()
        label = "摘要" if result_kind == "summary" else "复习题"
        try:
            self.conn.execute("BEGIN IMMEDIATE")
            cur = self.conn.execute(
                f"UPDATE chunks SET {column} = ? WHERE task_id = ? AND idx = ?",
                (value, task_id, idx),
            )
            if cur.rowcount != 1:
                raise ValueError(f"找不到任务 #{task_id} 的第 {idx + 1} 块")
            payload = json.dumps(
                {"chunk": idx, "result": result_kind}, ensure_ascii=False
            )
            self.conn.execute(
                "INSERT INTO checkpoints(task_id, stage, payload, created_at)"
                " VALUES (?, ?, ?, ?)",
                (task_id, result_kind, payload, ts),
            )
            cur = self.conn.execute(
                "UPDATE tasks SET status = 'queued', queue_order = ?, updated_at = ?"
                " WHERE id = ? AND status = 'running'",
                (self._next_queue_order(), ts, task_id),
            )
            if cur.rowcount != 1:
                raise ValueError(f"任务 #{task_id} 已不处于运行状态，无法保存分块")
            self.conn.execute(
                "INSERT INTO events(task_id, kind, level, message, created_at)"
                " VALUES (?, 'chunk_complete', 'info', ?, ?)",
                (task_id, f"第 {idx + 1} 块{label}已保存，任务让出执行槽", ts),
            )
            self.conn.commit()
        except Exception:
            self.conn.rollback()
            raise

    def reset_running(self) -> int:
        """重启后将运行中任务放回就绪队列原位置，保留已保存的阶段检查点。"""
        rows = self.conn.execute(
            "SELECT id FROM tasks WHERE status = 'running' ORDER BY id"
        ).fetchall()
        for row in rows:
            self.conn.execute(
                "UPDATE tasks SET status = 'queued', retry_at = NULL, updated_at = ?"
                " WHERE id = ?",
                (now(), row["id"]),
            )
        self.conn.commit()
        return len(rows)

    def promote_due_retries(self) -> int:
        """将到期任务重新放到就绪队列尾部。"""
        due = self.conn.execute(
            "SELECT id FROM tasks WHERE status = 'retry_wait' AND retry_at <= ?"
            " ORDER BY retry_at, id",
            (now(),),
        ).fetchall()
        for row in due:
            self.conn.execute(
                "UPDATE tasks SET status = 'queued', retry_at = NULL, error = NULL,"
                " queue_order = ?, updated_at = ? WHERE id = ?",
                (self._next_queue_order(), now(), row["id"]),
            )
        self.conn.commit()
        return len(due)

    def next_retry_at(self):
        row = self.conn.execute(
            "SELECT MIN(retry_at) FROM tasks WHERE status = 'retry_wait'"
        ).fetchone()
        return row[0] if row and row[0] else None

    def set_result(self, task_id: int, result_path: str):
        self.conn.execute(
            "UPDATE tasks SET result_path = ?, updated_at = ? WHERE id = ?",
            (result_path, now(), task_id),
        )
        self.conn.commit()

    # ---------- 分块 ----------
    def replace_chunks(self, task_id: int, texts):
        self.conn.execute("DELETE FROM chunks WHERE task_id = ?", (task_id,))
        self.conn.executemany(
            "INSERT INTO chunks(task_id, idx, text) VALUES (?, ?, ?)",
            [(task_id, index, text) for index, text in enumerate(texts)],
        )
        self.conn.commit()

    def get_chunks(self, task_id: int):
        rows = self.conn.execute(
            "SELECT * FROM chunks WHERE task_id = ? ORDER BY idx", (task_id,)
        ).fetchall()
        return [dict(row) for row in rows]

    def chunk_progress(self, task_id: int):
        row = self.conn.execute(
            "SELECT COUNT(*) AS total,"
            " SUM(CASE WHEN summary IS NOT NULL THEN 1 ELSE 0 END) AS summarized,"
            " SUM(CASE WHEN questions IS NOT NULL THEN 1 ELSE 0 END) AS questioned"
            " FROM chunks WHERE task_id = ?",
            (task_id,),
        ).fetchone()
        return {
            "total": row["total"],
            "summarized": row["summarized"] or 0,
            "questioned": row["questioned"] or 0,
        }

    def set_chunk_summary(self, task_id: int, idx: int, summary: str):
        self.conn.execute(
            "UPDATE chunks SET summary = ? WHERE task_id = ? AND idx = ?",
            (summary, task_id, idx),
        )
        self.conn.commit()

    def set_chunk_questions(self, task_id: int, idx: int, questions: str):
        self.conn.execute(
            "UPDATE chunks SET questions = ? WHERE task_id = ? AND idx = ?",
            (questions, task_id, idx),
        )
        self.conn.commit()

    # ---------- 日志与检查点 ----------
    def add_event(self, task_id, message: str, kind: str = "log", level: str = "info"):
        self.conn.execute(
            "INSERT INTO events(task_id, kind, level, message, created_at)"
            " VALUES (?, ?, ?, ?, ?)",
            (task_id, kind, level, message, now()),
        )
        self.conn.commit()

    def list_events(self, task_id=None, limit=50):
        if task_id is None:
            rows = self.conn.execute(
                "SELECT * FROM events ORDER BY id DESC LIMIT ?", (limit,)
            ).fetchall()
        else:
            rows = self.conn.execute(
                "SELECT * FROM events WHERE task_id = ? ORDER BY id DESC LIMIT ?",
                (task_id, limit),
            ).fetchall()
        return [dict(row) for row in rows]

    def checkpoint(self, task_id: int, stage: str, payload=None):
        self.conn.execute(
            "INSERT INTO checkpoints(task_id, stage, payload, created_at)"
            " VALUES (?, ?, ?, ?)",
            (task_id, stage, json.dumps(payload or {}, ensure_ascii=False), now()),
        )
        self.conn.commit()

    def count(self, table: str, where: str = "", params=()) -> int:
        if table not in {"tasks", "chunks", "events", "checkpoints"}:
            raise ValueError(table)
        sql = f"SELECT COUNT(*) FROM {table}"
        if where:
            sql += f" WHERE {where}"
        return self.conn.execute(sql, params).fetchone()[0]

    def count_model_calls(self) -> int:
        return self.count("events", "kind = 'model_call'")
