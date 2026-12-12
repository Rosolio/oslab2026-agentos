import os
import queue
import tempfile
import threading
import time
import unittest

from agentos.model import LocalModel
from agentos.tools import ToolTimeout, _run_with_timeout


class SlowMarkerModel:
    def __init__(self, started_path: str, marker_path: str, delay: float):
        self.started_path = started_path
        self.marker_path = marker_path
        self.delay = delay

    def complete(self, system: str, user: str) -> str:
        with open(self.started_path, "w", encoding="utf-8") as marker:
            marker.write("started")
        time.sleep(self.delay)
        with open(self.marker_path, "w", encoding="utf-8") as marker:
            marker.write("completed")
        return "completed"


class TimeoutIsolationTests(unittest.TestCase):
    def test_successful_model_call_returns_result(self):
        result = _run_with_timeout(
            LocalModel(),
            "Summarize the text.",
            "A process owns an address space.",
            timeout=5,
        )
        self.assertTrue(result)

    def test_model_call_can_run_from_gui_worker_thread(self):
        results = queue.Queue()

        def run_model():
            try:
                results.put(
                    _run_with_timeout(
                        LocalModel(),
                        "Summarize the text.",
                        "The scheduler selects a ready task.",
                        timeout=5,
                    )
                )
            except Exception as exc:  # noqa: BLE001 - collect thread errors for assertion
                results.put(exc)

        worker = threading.Thread(target=run_model)
        worker.start()
        worker.join(timeout=8)
        self.assertFalse(worker.is_alive(), "GUI worker thread did not finish")
        result = results.get_nowait()
        self.assertIsInstance(result, str)
        self.assertTrue(result)

    def test_timed_out_model_process_cannot_finish_later(self):
        with tempfile.TemporaryDirectory() as directory:
            started_path = os.path.join(directory, "started.txt")
            marker_path = os.path.join(directory, "late-result.txt")
            model = SlowMarkerModel(started_path, marker_path, delay=2.5)

            with self.assertRaises(ToolTimeout):
                _run_with_timeout(
                    model,
                    "system",
                    "user",
                    timeout=2,
                )

            self.assertTrue(os.path.exists(started_path))
            time.sleep(2.7)
            self.assertFalse(os.path.exists(marker_path))


if __name__ == "__main__":
    unittest.main()
