"""跨 SQLite 与文件系统的发布协议。每次发布前先持久化目标和内容摘要。"""
import hashlib
import os
import tempfile
import time

from . import config
from .pdf import hash_file
from .tools import ToolError


def report_path(store, task):
    root = os.path.realpath(config.WORK_DIR)
    suffix = task["suffix"]
    if suffix and not (suffix.startswith("_") and suffix[1:].isdigit()):
        raise ToolError("非法报告名")
    path = os.path.join(root, f"{task['id']:03d}_report{suffix}.md")
    if os.path.islink(path) or os.path.realpath(path) != path:
        raise ToolError("拒绝写入链接")
    sources = [t["path"] for t in store.list_tasks()] + [store.db_path, store.db_path + ".scheduler.lock"]
    if any(os.path.normcase(os.path.realpath(p)) == os.path.normcase(path) for p in sources):
        raise ToolError("报告目标与已登记的输入或系统文件冲突")
    if os.path.exists(path) and not os.path.isfile(path):
        raise ToolError("目标不是普通文件")
    return path


def publish(store, task, report):
    tid = task["id"]
    path = report_path(store, task)
    data = report.encode("utf-8")
    expected = hashlib.sha256(data).hexdigest()
    started = time.monotonic()
    old = store.conn.execute(
        "SELECT * FROM operations WHERE task_id=? AND kind='publish' AND status='pending'",
        (tid,)).fetchone()
    if old and (old["target"] != path or old["expected"] != expected):
        raise ToolError("未决报告目标或内容发生变化，请恢复原工作目录与任务版本")
    oid = old["id"] if old else store.start(tid, "publish", target=path, expected=expected)
    grant = store.operation(task["review_id"])

    def check():
        report_path(store, task)
        return hash_file(path) if os.path.exists(path) else None

    def conflict(actual):
        with store.atomic():
            store.finish(oid, "conflict", "文件内容与计划不符", time.monotonic() - started)
            store.pause(tid, "verify", f"报告 {path} 已有不同内容（{actual[:12]}）。可另存、批准覆盖或拒绝。",
                        target=path, expected=expected, observed=actual)

    actual = check()
    if actual == expected:
        detail = "核验匹配，保留已有报告，仅补登记"
    else:
        if actual and not (grant and grant["status"] == "overwrite" and
                           grant["target"] == path and grant["expected"] == expected
                           and grant["observed"] == actual):
            conflict(actual)
            return
        os.makedirs(os.path.dirname(path), exist_ok=True)
        fd, temp = tempfile.mkstemp(dir=os.path.dirname(path), prefix=".tmp_report_")
        try:
            with os.fdopen(fd, "wb") as f:
                f.write(data)
                f.flush()
                os.fsync(f.fileno())
            latest = check()
            if latest and latest != actual:
                conflict(latest)
                return
            if latest:
                os.replace(temp, path)
            else:
                # 新文件采用不覆盖已有路径的原子发布，避免检查后出现同名文件。
                try:
                    os.link(temp, path)
                except FileExistsError:
                    conflict(check())
                    return
        finally:
            if os.path.exists(temp):
                os.unlink(temp)
        detail = "未决报告缺失，已补写" if old else "报告已发布"
    if os.getenv("AGENTOS_CRASH_AFTER_PUBLISH") == "1":
        os._exit(92)
    with store.atomic():
        store.finish(oid, detail=detail, elapsed=time.monotonic() - started)
        store.update_task(tid, result_path=path, stage="done", status="done",
                          review_id=None, error=None, retry_at=None)
        store.checkpoint(tid, "done", {"result": path})
        store.add_event(tid, f"{detail}，任务完成：{path}", kind="publish")
