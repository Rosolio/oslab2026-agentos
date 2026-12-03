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
    status       TEXT NOT NULL DEFAULT 'queued',   -- queued / running / done / failed
    stage        TEXT NOT NULL DEFAULT 'extract',  -- extract / summarize / questions / write / done
    retry_count  INTEGER NOT NULL DEFAULT 0,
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
    kind       TEXT NOT NULL DEFAULT 'log',  -- log / model_call / recovery
    level      TEXT NOT NULL DEFAULT 'info',
    message    TEXT NOT NULL,
    created_at TEXT NOT NULL
);
"""

TASK_FIELDS = {"status", "stage", "retry_count", "error", "result_path", "title", "path"}


class Store:
    def __init__(self, db_path: str):
        self.db_path = db_path
        parent = os.path.dirname(os.path.abspath(db_path))
        if parent:
            os.makedirs(parent, exist_ok=True)
        self.conn = sqlite3.connect(db_path)
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript(SCHEMA)
        self.conn.commit()

    # ---------- 任务 ----------
    def add_task(self, path: str, title: str, content_hash: str):
        """返回 (task, created)。content_hash 唯一，重复提交直接复用已有任务。"""
        ts = now()
        try:
            cur = self.conn.execute(
                "INSERT INTO tasks(path, title, content_hash, created_at, updated_at)"
                " VALUES (?, ?, ?, ?, ?)",
                (path, title, content_hash, ts, ts),
            )
            self.conn.commit()
            return self.get_task(cur.lastrowid), True
        except sqlite3.IntegrityError:
            row = self.conn.execute(
                "SELECT * FROM tasks WHERE content_hash = ?", (content_hash,)
            ).fetchone()
            return dict(row), False

    def get_task(self, task_id: int):
        row = self.conn.execute("SELECT * FROM tasks WHERE id = ?", (task_id,)).fetchone()
        return dict(row) if row else None

    def list_tasks(self):
        rows = self.conn.execute("SELECT * FROM tasks ORDER BY id").fetchall()
        return [dict(r) for r in rows]

    def update_task(self, task_id: int, **fields):
        fields = {k: v for k, v in fields.items() if k in TASK_FIELDS}
        if not fields:
            return
        fields["updated_at"] = now()
        sets = ", ".join(f"{k} = ?" for k in fields)
        self.conn.execute(
            f"UPDATE tasks SET {sets} WHERE id = ?", (*fields.values(), task_id)
        )
        self.conn.commit()

    def next_queued(self):
        row = self.conn.execute(
            "SELECT * FROM tasks WHERE status = 'queued' ORDER BY id LIMIT 1"
        ).fetchone()
        return dict(row) if row else None

    def reset_running(self) -> int:
        """进程重启后，把所有 running 任务退回队列，保留 stage 作为恢复点。"""
        cur = self.conn.execute(
            "UPDATE tasks SET status = 'queued', updated_at = ? WHERE status = 'running'",
            (now(),),
        )
        self.conn.commit()
        return cur.rowcount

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
            [(task_id, i, t) for i, t in enumerate(texts)],
        )
        self.conn.commit()

    def get_chunks(self, task_id: int):
        rows = self.conn.execute(
            "SELECT * FROM chunks WHERE task_id = ? ORDER BY idx", (task_id,)
        ).fetchall()
        return [dict(r) for r in rows]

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
        return [dict(r) for r in rows]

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
