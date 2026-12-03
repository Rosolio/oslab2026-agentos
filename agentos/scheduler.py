"""任务调度器：SQLite 持久化 FIFO 队列，单执行槽位。

启动时先把上次残留的 running 任务退回队列（检查点仍在），
再按任务编号顺序逐个交给 Runtime；一个任务失败不会阻塞后续任务。
"""


class Scheduler:
    def __init__(self, store, runtime):
        self.store = store
        self.runtime = runtime

    def recover(self) -> int:
        count = self.store.reset_running()
        if count:
            self.store.add_event(None, f"检测到 {count} 个未完成任务，已从检查点恢复", kind="recovery")
        return count

    def run(self, limit=None) -> int:
        self.recover()
        executed = 0
        while limit is None or executed < limit:
            task = self.store.next_queued()
            if task is None:
                break
            self.runtime.run(task)
            executed += 1
        return executed
