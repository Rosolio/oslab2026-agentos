"""有界异步轮转调度器，并为共享数据库提供跨进程互斥。"""

import os
import time
import queue
from concurrent.futures import ThreadPoolExecutor

from . import config
from datetime import datetime, timezone


class SchedulerLockError(RuntimeError):
    """另一个进程已持有此数据库的调度器锁。"""


class SchedulerLock:
    def __init__(self, db_path):
        self.path = os.path.realpath(db_path) + ".scheduler.lock"
        self.file = None

    def __enter__(self):
        self.file = open(self.path, "a+b")
        self.file.seek(0, os.SEEK_END)
        if self.file.tell() == 0:
            self.file.write(b"\0")
            self.file.flush()
        self.file.seek(0)
        try:
            if os.name == "nt":
                import msvcrt

                msvcrt.locking(self.file.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(self.file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            self.file.close()
            self.file = None
            raise SchedulerLockError(
                f"数据库已有调度器运行，无法获取锁：{self.path}"
            ) from exc
        return self

    def __exit__(self, exc_type, exc, traceback):
        if self.file is None:
            return
        try:
            self.file.seek(0)
            if os.name == "nt":
                import msvcrt

                msvcrt.locking(self.file.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl

                fcntl.flock(self.file.fileno(), fcntl.LOCK_UN)
        finally:
            self.file.close()
            self.file = None


class Scheduler:
    def __init__(self, store, runtime):
        self.store = store
        self.runtime = runtime

    def recover(self) -> int:
        count = self.store.recover()
        if count:
            self.store.add_event(
                None,
                f"检测到 {count} 个未完成任务，已从检查点恢复",
                kind="recovery",
            )
        return count

    def run(self, limit=None, wait_for_retry=True) -> int:
        capacity = config.CONCURRENCY
        completed = queue.Queue()
        pending = {}

        def wake(future):
            self.runtime.wake(pending.pop(future), future.result())

        with SchedulerLock(self.store.db_path), ThreadPoolExecutor(max_workers=capacity) as pool:
            self.recover()
            executed = 0
            while True:
                while not completed.empty():
                    wake(completed.get_nowait())
                can_dispatch = limit is None or executed < limit
                if can_dispatch and len(pending) < capacity:
                    self.store.promote_due_retries()
                    task = self.store.claim()
                    if task:
                        scheduled = self.runtime.dispatch(task, pool)
                        executed += 1
                        if scheduled:
                            future, oid = scheduled
                            pending[future] = oid
                            future.add_done_callback(completed.put)
                        continue

                # 到达派发上限后仍接收全部已发请求，避免正常退出留下未决调用。
                due = self.store.next_retry_at() if can_dispatch and wait_for_retry else None
                if pending:
                    try:
                        timeout = 0.5 if can_dispatch and len(pending) < capacity else None
                        wake(completed.get(timeout=timeout))
                    except queue.Empty:
                        pass
                elif due:
                    delay = (datetime.fromisoformat(due) - datetime.now(timezone.utc)).total_seconds()
                    time.sleep(max(0, min(delay, 1)))
                else:
                    return executed
