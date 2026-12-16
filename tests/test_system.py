"""隔离数据库、离线替身和真实子进程，禁止向外部 API 发送测试文档。"""
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

from agentos import config, views
from agentos.model import LocalModel
from agentos.pdf import hash_file
from agentos.runtime import AgentRuntime
from agentos.scheduler import Scheduler, SchedulerLock, SchedulerLockError
from agentos.store import Store
from agentos.tools import ToolRuntime


class FakeService:
    model_id = "offline-test"

    def complete(self, system, user):
        self.usage = (12, 7)
        return "offline result"


class SlowFirst(LocalModel):
    def complete(self, system, user):
        if "slow" in user:
            time.sleep(0.9)
        return "finished"


class SystemTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.work = self.root / "reports"
        self.work.mkdir()
        self.report = self.work / "001_report.md"
        self.db = str(self.root / "tasks.db")
        self.store = Store(self.db)
        self.addCleanup(self.store.close)
        settings = patch.multiple(config, WORK_DIR=str(self.work), CONCURRENCY=2,
                                  CALL_LIMIT=100, TIME_LIMIT=600, TOKEN_LIMIT=200000,
                                  CHUNK_SIZE=600, MAX_TASK_RETRIES=0)
        settings.start()
        self.addCleanup(settings.stop)
        env = patch.dict(os.environ, AGENTOS_MODEL="local", AGENTOS_WORK=str(self.work),
                         AGENTOS_DB=self.db, AGENTOS_INJECT_SLOW="0", AGENTOS_INJECT_FAILURES="0",
                         AGENTOS_CRASH_BEFORE_CHUNK_COMMIT="0", AGENTOS_CRASH_AFTER_CALLS="0",
                         AGENTOS_CRASH_AFTER_PUBLISH="0", AGENTOS_TIMEOUT="10")
        env.start()
        self.addCleanup(env.stop)

    def add(self, text="one"):
        path = self.root / (text + ".txt")
        path.write_text(text, encoding="utf-8")
        return self.store.add_task(str(path), text, hash_file(path))[0]["id"]

    def schedule(self, model=None, limit=None):
        tools = ToolRuntime(self.store, model or LocalModel(), timeout=8, max_retries=2)
        return Scheduler(self.store, AgentRuntime(self.store, tools)).run(limit=limit)

    def task(self, tid=1):
        return self.store.get_task(tid)

    def crash(self, var, code):
        p = subprocess.run([sys.executable, "-B", "-m", "agentos", "run"],
                           env={**os.environ, var: "1"}, capture_output=True, timeout=25)
        self.assertEqual(p.returncode, code, p.stderr)

    def test_block_wake_and_bound(self):
        self.add("slow")
        self.add("fast")
        self.add("third")
        self.schedule(SlowFirst())
        events = list(reversed(self.store.list_events(limit=200)))
        actions = [(e["kind"], e["task_id"]) for e in events]
        self.assertLess(actions.index(("chunk_complete", 2)), actions.index(("chunk_complete", 1)))
        self.assertLess(actions.index(("chunk_complete", 2)), actions.index(("block", 3)))
        self.assertTrue(all(t["status"] == "done" for t in self.store.list_tasks()))

    def test_limit_drains_and_retries_count(self):
        self.add()
        os.environ["AGENTOS_INJECT_FAILURES"] = "1"
        self.assertEqual(self.schedule(limit=1), 1)
        self.assertEqual(self.task()["status"], "queued")
        self.assertEqual(self.task()["calls"], 1)
        self.assertEqual(self.store.operations(1)[-1]["status"], "failed")
        os.environ["AGENTOS_INJECT_FAILURES"] = "0"
        self.schedule()
        self.assertEqual(self.task()["calls"], 3)
        self.assertEqual(self.task()["tokens"], 0)

    def test_quota_pause_resume(self):
        config.CALL_LIMIT = 1
        self.add()
        self.schedule()
        self.assertEqual(self.task()["status"], "budget_wait")
        self.assertEqual(self.schedule(), 0)
        self.store.decide(1, "budget", calls=1)
        self.schedule()
        self.assertEqual(self.task()["status"], "done")
        self.assertEqual(self.task()["calls"], 2)

    def test_time_budget(self):
        config.TIME_LIMIT = 0
        self.add()
        self.schedule()
        self.assertEqual(self.task()["calls"], 0)
        self.store.decide(1, "budget", seconds=10)
        self.schedule()
        self.assertEqual(self.task()["status"], "done")

    def test_budget_approval_and_model_change(self):
        config.TOKEN_LIMIT = 1
        self.add()
        service = FakeService()
        self.schedule(service)
        self.assertEqual(self.task()["status"], "approval")
        self.assertEqual(self.task()["calls"], 0)
        with self.assertRaises(ValueError):
            self.store.decide(1, "approve", review_id=999)
        self.store.decide(1, "approve")
        self.schedule(service)
        self.assertEqual(self.task()["status"], "budget_wait")
        self.store.decide(1, "budget", tokens=5000)
        self.schedule(service, limit=1)
        self.assertEqual(self.task()["tokens"], 19)
        service.model_id = "different"
        self.schedule(service)
        self.assertEqual(self.task()["status"], "approval")
        self.store.decide(1, "local")
        self.schedule(service)
        self.assertEqual(self.task()["tokens"], 19)
        self.assertIn("12/7", views.details(self.store, self.task()))

    def test_uncertain_does_not_resend(self):
        self.add()
        self.store.update_task(1, status="blocked")
        oid = self.store.start(1, "summary", model="FakeService", reserved=500, deadline=8)
        with self.assertRaises(ValueError):
            self.store.delete_task(1)
        self.schedule(FakeService())
        self.assertEqual(self.task()["status"], "uncertain")
        self.assertEqual(self.task()["tokens"], 500)
        self.assertEqual(self.store.operation(oid)["status"], "interrupted")
        self.store.decide(1, "reject")
        self.assertEqual(self.schedule(), 0)

    def test_lock_precedes_recovery(self):
        self.add()
        self.store.update_task(1, status="blocked")
        with SchedulerLock(self.db), self.assertRaises(SchedulerLockError):
            self.schedule()
        self.assertEqual(self.task()["status"], "blocked")

    def test_precommit_rollback(self):
        self.add()
        self.crash("AGENTOS_CRASH_BEFORE_CHUNK_COMMIT", 91)
        self.assertEqual(self.store.count_model_calls(), 0)
        self.assertIsNone(self.store.get_chunks(1)[0]["summary"])
        self.schedule()
        self.assertEqual(self.task()["calls"], 3)

    def test_postcommit_resume(self):
        self.add()
        self.crash("AGENTOS_CRASH_AFTER_CALLS", 91)
        self.assertEqual(self.store.count_model_calls(), 1)
        self.assertTrue(self.store.get_chunks(1)[0]["summary"])
        self.schedule()
        self.assertEqual(self.task()["calls"], 2)

    def test_publish_reconcile(self):
        self.add()
        self.crash("AGENTOS_CRASH_AFTER_PUBLISH", 92)
        before = self.report.stat().st_mtime_ns
        self.schedule()
        self.assertEqual(before, self.report.stat().st_mtime_ns)
        self.assertEqual(self.task()["status"], "done")
        self.assertIn("补登记", self.store.operations(1)[-1]["detail"])

    def test_missing_report(self):
        self.add()
        self.crash("AGENTOS_CRASH_AFTER_PUBLISH", 92)
        self.report.unlink()
        self.schedule()
        self.assertTrue(self.report.exists())
        self.assertIn("补写", self.store.operations(1)[-1]["detail"])

    def test_changed_report_recheck_then_save_as(self):
        self.add()
        self.crash("AGENTOS_CRASH_AFTER_PUBLISH", 92)
        self.report.write_text("edited")
        self.schedule()
        self.assertEqual(self.task()["status"], "verify")
        self.store.decide(1, "overwrite")
        self.report.write_text("edited again")
        self.schedule()
        self.assertEqual(self.task()["status"], "verify")
        self.store.decide(1, "save-as")
        self.schedule()
        self.assertEqual(self.report.read_text(), "edited again")
        self.assertTrue(Path(self.task()["result_path"]).exists())

    def test_approve_overwrite(self):
        self.add()
        self.report.write_text("old")
        self.schedule()
        self.store.decide(1, "overwrite")
        self.schedule()
        self.assertIn("课程资料整理报告", self.report.read_text(encoding="utf8"))

    def test_source_cannot_be_report_target(self):
        self.report.write_text("input")
        self.store.add_task(str(self.report), "input", hash_file(self.report))
        self.schedule()
        self.assertEqual(self.task()["status"], "failed")
        self.assertEqual(self.report.read_text(), "input")

    def test_migrate_legacy(self):
        path = str(self.root / "legacy.db")
        old = sqlite3.connect(path)
        old.execute("CREATE TABLE tasks(id INTEGER PRIMARY KEY, status TEXT, title TEXT)")
        old.execute("INSERT INTO tasks VALUES(1,'done','existing')")
        old.commit()
        old.close()
        new = Store(path)
        self.addCleanup(new.close)
        self.assertEqual(new.get_task(1)["title"], "existing")
        self.assertEqual(new.get_task(1)["calls"], 0)

    def test_remote_timeout_pauses_before_resend(self):
        from agentos.tools import ToolTimeout

        self.add()
        service = FakeService()
        self.schedule(service)
        self.store.decide(1, "approve")
        outcome = (None, None, ToolTimeout("offline timeout"), 0.1)
        with patch.object(ToolRuntime, "request", return_value=outcome):
            self.schedule(service)
        self.assertEqual(self.task()["status"], "uncertain")
        self.assertEqual(self.task()["calls"], 1)
        self.assertEqual(self.schedule(service), 0)
        self.store.decide(1, "approve")
        self.schedule(service)
        self.assertEqual(self.task()["status"], "done")
        self.assertEqual(self.task()["calls"], 3)

    def test_time_exhaustion_pauses_even_without_retries(self):
        from agentos.tools import ToolTimeout

        config.TIME_LIMIT = 1
        self.add()
        with patch.object(ToolRuntime, "request", return_value=(
                None, None, ToolTimeout("time exhausted"), 1.01)):
            self.schedule()
        self.assertEqual(self.task()["status"], "budget_wait")
        self.assertEqual(self.task()["calls"], 1)

    def test_deleting_task_also_removes_operations(self):
        self.add()
        self.schedule(FakeService())
        self.assertGreater(self.store.count("operations"), 0)
        self.store.delete_task(1)
        self.assertEqual(self.store.count("operations"), 0)
