import tempfile
import unittest
from pathlib import Path

from agentos.store import Store


class TaskDeletionTests(unittest.TestCase):
    def test_deleting_task_removes_task_data_and_events(self):
        with tempfile.TemporaryDirectory() as directory:
            store = Store(str(Path(directory) / "state.db"))
            task, _created = store.add_task("lecture.pdf", "lecture", "hash-a")
            store.replace_chunks(task["id"], ["first chunk"])
            store.checkpoint(task["id"], "extract", {"chunks": 1})
            store.add_event(task["id"], "queued")

            deleted = store.delete_task(task["id"])

            self.assertEqual(deleted["id"], task["id"])
            self.assertIsNone(store.get_task(task["id"]))
            self.assertEqual(store.count("chunks"), 0)
            self.assertEqual(store.count("checkpoints"), 0)
            self.assertEqual(store.count("events"), 0)
            store.close()

    def test_running_task_cannot_be_deleted(self):
        with tempfile.TemporaryDirectory() as directory:
            store = Store(str(Path(directory) / "state.db"))
            task, _created = store.add_task("lecture.pdf", "lecture", "hash-a")
            store.update_task(task["id"], status="running")

            with self.assertRaisesRegex(ValueError, "运行中的任务不能删除"):
                store.delete_task(task["id"])

            self.assertIsNotNone(store.get_task(task["id"]))
            store.close()


if __name__ == "__main__":
    unittest.main()
