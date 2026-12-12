"""单执行槽位调度器：按入队顺序执行，并让延迟重试任务暂时阻塞。"""

import time
from datetime import datetime, timezone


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
            seconds_until_retry = (retry_time - datetime.now(timezone.utc)).total_seconds()
            if seconds_until_retry > 0:
                time.sleep(min(seconds_until_retry, 1.0))
        return executed
