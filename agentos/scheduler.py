"""单执行槽位轮转调度器，并为共享数据库提供跨进程互斥。"""

import os
import time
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
        count = self.store.reset_running()
        if count:
            self.store.add_event(
                None,
                f"检测到 {count} 个未完成任务，已从检查点恢复",
                kind="recovery",
            )
        return count

    def run(self, limit=None, wait_for_retry=True) -> int:
        with SchedulerLock(self.store.db_path):
            self.recover()
            executed = 0
            while limit is None or executed < limit:
                self.store.promote_due_retries()
                task = self.store.next_queued()
                if task is not None:
                    self.runtime.run(task)
                    executed += 1
                    continue

                retry_at = self.store.next_retry_at()
                if retry_at is None or not wait_for_retry:
                    break
                retry_time = datetime.fromisoformat(retry_at)
                seconds_until_retry = (
                    retry_time - datetime.now(timezone.utc)
                ).total_seconds()
                if seconds_until_retry > 0:
                    time.sleep(min(seconds_until_retry, 1.0))
            return executed
