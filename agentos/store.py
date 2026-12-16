"""SQLite 持久化状态库：任务、文本分块、检查点与运行日志。"""

from contextlib import contextmanager
import json
import time

from . import config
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

CREATE TABLE IF NOT EXISTS operations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id INTEGER NOT NULL,
    kind TEXT NOT NULL,
    idx INTEGER,
    model TEXT,
    status TEXT NOT NULL,
    started TEXT NOT NULL,
    ended TEXT,
    elapsed REAL DEFAULT 0,
    input_tokens INTEGER DEFAULT 0,
    output_tokens INTEGER DEFAULT 0,
    usage_source TEXT DEFAULT '',
    reserved INTEGER DEFAULT 0,
    deadline REAL DEFAULT 0,
    target TEXT,
    expected TEXT,
    observed TEXT,
    detail TEXT DEFAULT ''
);
CREATE INDEX IF NOT EXISTS ops_task ON operations(task_id, id);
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
    "path", "grant_key", "force_local", "attempt", "review_id", "suffix",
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
        self.depth = 0
        self._begin()
        self._migrate_tasks()
        self._commit()

    def _begin(self):
        if not self.depth:
            self.conn.execute("BEGIN IMMEDIATE")

    def _commit(self):
        if not self.depth:
            self.conn.commit()

    @contextmanager
    def atomic(self):
        """允许复用各写入方法，只由最外层提交。"""
        self._begin()
        self.depth += 1
        try:
            yield
        except BaseException:
            self.conn.rollback()
            raise
        finally:
            self.depth -= 1
        self._commit()

    def close(self):
        self.conn.close()

    def _migrate_tasks(self):
        columns = {
            row["name"] for row in self.conn.execute("PRAGMA table_info(tasks)")
        }
        migrations = (
            ("call_limit", "INTEGER NOT NULL DEFAULT 100"),
            ("time_limit", "INTEGER NOT NULL DEFAULT 600"),
            ("token_limit", "INTEGER NOT NULL DEFAULT 200000"),
            ("calls", "INTEGER NOT NULL DEFAULT 0"),
            ("elapsed", "REAL NOT NULL DEFAULT 0"),
            ("tokens", "INTEGER NOT NULL DEFAULT 0"),
            ("attempt", "INTEGER NOT NULL DEFAULT 0"),
            ("grant_key", "TEXT"),
            ("force_local", "INTEGER NOT NULL DEFAULT 0"),
            ("review_id", "INTEGER"),
            ("suffix", "TEXT NOT NULL DEFAULT ''"),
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
            self._begin()
            cur = self.conn.execute(
                "INSERT INTO tasks(path, title, content_hash, created_at, updated_at)"
                " VALUES (?, ?, ?, ?, ?)",
                (path, title, content_hash, ts, ts),
            )
            task_id = cur.lastrowid
            self.conn.execute(
                "UPDATE tasks SET queue_order = ?, call_limit=?, time_limit=?, token_limit=? WHERE id = ?",
                (self._next_queue_order(), config.CALL_LIMIT, config.TIME_LIMIT, config.TOKEN_LIMIT, task_id),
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
            if task["status"] in ("running", "blocked"):
                raise ValueError("运行中的任务不能删除")

            for table in ("chunks", "checkpoints", "events", "operations"):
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
                " WHERE id = ? AND status IN ('running','blocked')",
                (self._next_queue_order(), ts, task_id),
            )
            if cur.rowcount != 1:
                raise ValueError(f"任务 #{task_id} 已不处于运行状态，无法保存分块")
            self.conn.execute(
                "INSERT INTO events(task_id, kind, level, message, created_at)"
                " VALUES (?, 'chunk_complete', 'info', ?, ?)",
                (task_id, f"第 {idx + 1} 块{label}已保存，任务唤醒并排到队尾", ts),
            )
            self.conn.commit()
        except Exception:
            self.conn.rollback()
            raise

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
        if table not in {"tasks", "chunks", "events", "checkpoints", "operations"}:
            raise ValueError(table)
        sql = f"SELECT COUNT(*) FROM {table}"
        if where:
            sql += f" WHERE {where}"
        return self.conn.execute(sql, params).fetchone()[0]

    def count_model_calls(self) -> int:
        return self.count("events", "kind = 'model_call'")

    def claim(self):
        with self.atomic():
            task = self.next_queued()
            if task:
                self.update_task(task["id"], status="running", error=None)
            return task

    def operations(self, tid):
        return [dict(r) for r in self.conn.execute(
            "SELECT * FROM operations WHERE task_id=? ORDER BY id", (tid,))]

    def operation(self, oid):
        row = self.conn.execute("SELECT * FROM operations WHERE id=?", (oid,)).fetchone()
        return dict(row) if row else None

    def start(self, tid, kind, *, idx=None, model=None, target=None, expected=None,
              observed=None, reserved=0, deadline=0, detail=""):
        cur = self.conn.execute(
            "INSERT INTO operations(task_id,kind,status,started,idx,model,target,"
            "expected,observed,reserved,deadline,detail) VALUES (?,?,'pending',?,?,?,?,?,?,?,?,?)",
            (tid, kind, datetime.now(timezone.utc).isoformat(timespec="milliseconds"),
             idx, model, target, expected, observed, reserved, deadline, detail))
        self._commit()
        return cur.lastrowid

    def finish(self, oid, status="ok", detail="", elapsed=0, usage=(0, 0, "")):
        """结算操作。未返回用量的在线请求按预留值保守计入。"""
        with self.atomic():
            op = self.operation(oid)
            if op["status"] != "pending":
                raise ValueError(f"操作 {oid} 已结算")
            incoming, outgoing, source = usage
            if op["reserved"] and not source:
                incoming, outgoing, source = op["reserved"], 0, "reserved"
            self.conn.execute(
                "UPDATE operations SET status=?,ended=?,elapsed=?,input_tokens=?,"
                "output_tokens=?,usage_source=?,detail=? WHERE id=?",
                (status, datetime.now(timezone.utc).isoformat(timespec="milliseconds"),
                 elapsed, incoming, outgoing, source, detail or op["detail"], oid))
            self.conn.execute(
                "UPDATE tasks SET elapsed=elapsed+?, tokens=tokens+? WHERE id=?",
                (elapsed, incoming + outgoing, op["task_id"]))

    @contextmanager
    def measure(self, tid, kind):
        oid = self.start(tid, kind)
        started = time.monotonic()
        try:
            yield
        except Exception as exc:
            self.finish(oid, "failed", str(exc), time.monotonic() - started)
            raise
        self.finish(oid, elapsed=time.monotonic() - started)

    def enqueue(self, tid, **fields):
        self.update_task(tid, status="queued", queue_order=self._next_queue_order(),
                         error=None, retry_at=None, **fields)

    def pause(self, tid, status, reason, **metadata):
        with self.atomic():
            oid = self.start(tid, status, detail=reason, **metadata)
            self.update_task(tid, status=status, error=reason, review_id=oid)
            self.add_event(tid, reason, kind=status, level="warn")

    def decide(self, tid, action, *, calls=0, seconds=0, tokens=0, review_id=None):
        """判断和变更在同一写事务，避免重复批准或对过期弹窗作出决定。"""
        with self.atomic():
            task = self.get_task(tid)
            if not task:
                raise ValueError("任务不存在")
            status = task["status"]
            oid = task["review_id"]
            if review_id is not None and review_id != oid:
                raise ValueError("审批已变化，请刷新后重新核对")
            if action == "budget":
                if status not in ("queued", "budget_wait", "approval", "verify", "uncertain"):
                    raise ValueError("请在任务就绪或暂停时追加预算")
                if min(calls, seconds, tokens) < 0 or not any((calls, seconds, tokens)):
                    raise ValueError("请提供非负额度，至少一项大于零")
                self.conn.execute(
                    "UPDATE tasks SET call_limit=call_limit+?,time_limit=time_limit+?,"
                    "token_limit=token_limit+? WHERE id=?", (calls, seconds, tokens, tid))
                if status == "budget_wait":
                    self.finish(oid, "resumed")
                    self.enqueue(tid, review_id=None)
                message = f"追加 {calls} 次、{seconds} 秒、{tokens} Token"
            else:
                if status not in ("approval", "verify", "uncertain") or not oid:
                    raise ValueError("任务没有待审批事项")
                op = self.operation(oid)
                message = f"操作 #{oid} {action} · {op['detail']}"
                if action == "reject":
                    self.update_task(tid, status="rejected", error="用户拒绝", review_id=None)
                elif action == "local" and status != "verify":
                    self.enqueue(tid, force_local=1, grant_key=None, review_id=None, attempt=0)
                elif action == "save-as" and status == "verify":
                    self.enqueue(tid, suffix=f"_{oid}", review_id=None)
                elif action == "approve" and status in ("approval", "uncertain"):
                    self.enqueue(tid, grant_key=op["expected"], review_id=None)
                elif action == "overwrite" and status == "verify":
                    self.enqueue(tid, review_id=oid)
                else:
                    raise ValueError("操作与当前等待原因不匹配")
                self.finish(oid, action)
            self.finish(self.start(tid, action, detail=message))
            self.add_event(tid, message, kind="decision")

    def recover(self):
        """仅在持有调度器锁时调用。未决发布由写入阶段按原计划核验。"""
        with self.atomic():
            rows = self.conn.execute(
                "SELECT id FROM tasks WHERE status IN ('running','blocked') ORDER BY id"
            ).fetchall()
            for row in rows:
                tid = row["id"]
                pending = self.conn.execute(
                    "SELECT * FROM operations WHERE task_id=? AND status='pending'", (tid,)
                ).fetchall()
                self.enqueue(tid)
                for op in pending:
                    if op["kind"] == "publish":
                        continue
                    self.finish(op["id"], "interrupted", "中断，结果未知", op["deadline"])
                    if op["reserved"]:
                        self.pause(tid, "uncertain",
                                   f"在线操作 #{op['id']} {op['model']} 中断，可能已计费。批准将重发该块。",
                                   model=op["model"], expected=op["expected"], idx=op["idx"])
            return len(rows)
