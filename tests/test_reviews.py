"""真实 Tk 控件与调度器，全部文档、密钥和模型响应均为临时测试数据。"""

import gc
import os
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from agentos import config
from agentos.model import DeepSeekAuthError
from agentos.pdf import hash_file
from agentos.tools import ToolRuntime

try:
    import tkinter as tk
    from agentos.gui import AgentOSApp
    from agentos.reviews import InputDialog
except ImportError:
    tk = None


@unittest.skipIf(tk is None, "未安装 Tk")
class ReviewTests(unittest.TestCase):
    def setUp(self):
        # 在 Tk 主线程回收上个窗口的循环引用，避免后台线程触发 Tcl 析构。
        gc.collect()
        self.addCleanup(gc.collect)
        try:
            self.root = tk.Tk()
        except tk.TclError as exc:
            self.skipTest(str(exc))
        self.root.withdraw()
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.base = Path(folder.name)
        self.use(patch.dict(os.environ, AGENTOS_MODEL="deepseek", DEEPSEEK_API_KEY="",
                            AGENTOS_CRASH_AFTER_CALLS="0", AGENTOS_CRASH_BEFORE_CHUNK_COMMIT="0",
                            AGENTOS_CRASH_AFTER_PUBLISH="0", AGENTOS_INJECT_FAILURES="0"))
        self.use(patch.multiple(config, WORK_DIR=str(self.base), DB_PATH=str(self.base / "state.db"),
                                CALL_LIMIT=10, TIME_LIMIT=600, TOKEN_LIMIT=50000, CHUNK_SIZE=600))
        self.prompt = self.use(patch("agentos.reviews.InputDialog")).return_value.ask
        self.prompt.return_value = "sample-input"
        self.validate = self.use(patch("agentos.reviews.DeepSeekModel.validate_credentials", return_value=True))
        self.request = self.use(patch.object(ToolRuntime, "request", return_value=("answer", (5, 2), None, 0.1)))
        self.use(patch("agentos.reviews.messagebox.askyesno", return_value=True))
        self.errors = self.use(patch("agentos.gui.messagebox.showerror"))
        self.app = AgentOSApp(self.root)
        self.store = self.app.store
        self.addCleanup(self.close)

    def use(self, mock):
        self.addCleanup(mock.stop)
        return mock.start()

    def close(self):
        if self.app.worker:
            self.app.worker.join(5)
        self.app._close()
        self.assertIsNone(self.app.session.current())

    def add(self, title, ext=".txt"):
        path = self.base / (title + ext)
        path.write_text(title, encoding="utf8")
        return self.store.add_task(str(path), title, hash_file(path))[0]["id"]

    def until(self, condition):
        deadline = time.monotonic() + 8
        while time.monotonic() < deadline:
            self.root.update()
            self.errors.assert_not_called()
            if condition():
                return
            time.sleep(0.02)
        self.fail(str([(t["id"], t["status"], t["error"]) for t in self.store.list_tasks()]))

    def wait_dialog(self, tid=1):
        self.until(lambda: self.app.dialog is not None and self.app.dialog.tid == tid)
        return self.app.dialog

    def wait_idle(self):
        self.until(lambda: self.app.worker is None and (not self.app.dialog or self.app.dialog.validation is None))

    def test_prompt_after_approval_and_reuse(self):
        self.add("a")
        self.add("b")
        self.app._run_queue()
        first = self.wait_dialog()
        self.prompt.assert_not_called()
        self.validate.assert_not_called()
        self.request.assert_not_called()
        first.buttons["approve"].invoke()
        second = self.wait_dialog(2)
        self.assertEqual(self.store.get_task(2)["calls"], 0)
        second.buttons["approve"].invoke()
        self.wait_idle()
        self.assertEqual([t["status"] for t in self.store.list_tasks()], ["done", "done"])
        self.prompt.assert_called_once()
        self.validate.assert_called_once()
        self.assertEqual(self.request.call_count, 4)
        self.assertNotIn("sample-input", "\n".join(self.store.conn.iterdump()))
        self.app.clear_key.invoke()
        self.assertIsNone(self.app.session.current())
        self.add("c")
        self.app._run_queue()
        self.wait_dialog(3).buttons["approve"].invoke()
        self.wait_idle()
        self.assertEqual(self.prompt.call_count, 2)

    def test_later_reopen_local_and_reject(self):
        self.add("a")
        self.add("b")
        self.app._run_queue()
        self.wait_dialog().dismiss()
        self.wait_dialog(2).buttons["reject"].invoke()
        self.app._refresh_tasks()
        self.assertIsNone(self.app.dialog)
        self.app.tasks.selection_set("1")
        self.app._inspect()
        self.app.dialog.buttons["local"].invoke()
        self.wait_idle()
        self.assertEqual(self.store.get_task(1)["status"], "done")
        self.assertEqual(self.store.get_task(2)["status"], "rejected")
        self.prompt.assert_not_called()
        self.validate.assert_not_called()

    def test_cancel_bad_key_retry_without_approval_loss(self):
        self.add("a")
        self.app._run_queue()
        d = self.wait_dialog()
        self.prompt.side_effect = [None, "bad", "good"]
        self.validate.side_effect = [DeepSeekAuthError("bad"), True]
        d.buttons["approve"].invoke()
        self.validate.assert_not_called()
        d.buttons["approve"].invoke()
        self.until(lambda: d.validation is None)
        self.assertEqual(self.store.get_task(1)["status"], "approval")
        self.assertIsNone(self.app.session.current())
        self.request.assert_not_called()
        d.buttons["approve"].invoke()
        self.wait_idle()
        self.assertEqual(self.store.get_task(1)["status"], "done")

    def test_bad_pdf_does_not_request_key(self):
        self.add("broken", ".pdf")
        self.app._run_queue()
        self.wait_idle()
        self.assertEqual(self.store.get_task(1)["status"], "failed")
        self.prompt.assert_not_called()
        self.validate.assert_not_called()

    def test_expired_key_needs_new_decision(self):
        self.add("a")
        self.request.side_effect = [(None, None, DeepSeekAuthError(), 0.1),
                                    ("summary", (1, 2), None, 0.1), ("quiz", (1, 1), None, 0.1)]
        self.app._run_queue()
        first = self.wait_dialog()
        first.buttons["approve"].invoke()
        self.until(lambda: self.app.dialog is not None and self.app.dialog is not first)
        self.assertIsNone(self.app.session.current())
        self.assertEqual(self.request.call_count, 1)
        self.app.dialog.buttons["approve"].invoke()
        self.wait_idle()
        self.assertEqual(self.prompt.call_count, 2)
        self.assertEqual(self.store.get_task(1)["status"], "done")

    def test_budget_auto_resume_and_env_key(self):
        os.environ["DEEPSEEK_API_KEY"] = "example-only"
        config.CALL_LIMIT = 1
        self.add("a")
        self.app._run_queue()
        d = self.wait_dialog()
        self.validate.assert_not_called()
        d.buttons["approve"].invoke()
        self.until(lambda: self.app.dialog is not None and self.app.dialog.status == "budget_wait")
        self.prompt.assert_not_called()
        self.prompt.return_value = "1 0 0"
        self.app.dialog.buttons["budget"].invoke()
        self.wait_idle()
        self.assertEqual(self.store.get_task(1)["status"], "done")
        self.validate.assert_called_once()

    def test_dismiss_during_validation_never_sends(self):
        self.add("a")
        gate = threading.Event()
        self.validate.side_effect = lambda: gate.wait(3)
        self.app._run_queue()
        d = self.wait_dialog()
        d.buttons["approve"].invoke()
        result = d.validation
        d.dismiss()
        gate.set()
        result.get(timeout=3)
        self.app._refresh_tasks()
        self.assertIsNone(self.app.session.current())
        self.assertEqual(self.store.get_task(1)["status"], "approval")
        self.request.assert_not_called()

    def test_stale_approval_during_validation(self):
        self.add("a")
        gate = threading.Event()
        self.validate.side_effect = lambda: gate.wait(3)
        self.app._run_queue()
        d = self.wait_dialog()
        d.buttons["approve"].invoke()
        self.store.decide(1, "reject", review_id=d.rid)
        gate.set()
        self.until(lambda: d.validation is None)
        self.assertEqual(self.store.get_task(1)["status"], "rejected")
        self.assertIsNone(self.app.session.current())
        self.request.assert_not_called()

    def test_approval_from_previous_gui_session(self):
        tid = self.add("a")
        self.store.pause(tid, "approval", "等待外发审批", model=self.app.session.name,
                         expected=self.store.get_task(tid)["content_hash"] + "|" + self.app.session.name)
        self.app._refresh_tasks()
        d = self.wait_dialog(tid)
        d.buttons["approve"].invoke()
        self.wait_idle()
        self.assertEqual(self.store.get_task(tid)["status"], "done")
        self.validate.assert_called_once()

    def test_input_buttons_fit_at_different_scales(self):
        scale = self.root.tk.call("tk", "scaling")
        self.addCleanup(self.root.tk.call, "tk", "scaling", scale)
        for percent in (100, 125, 150, 175, 200):
            self.root.tk.call("tk", "scaling", 96 * percent / 7200)
            for secret in (True, False):
                with self.subTest(scale=percent, secret=secret):
                    dialog = InputDialog(self.root, "输入", "一段会随着字号增加而自动换行的提示文字。" * 2,
                                         "验证并继续" if secret else "确认追加",
                                         secret=secret, initial="" if secret else "20 120 20000")
                    try:
                        dialog.attributes("-alpha", 0)
                        dialog.deiconify()
                        dialog.geometry("100x50")
                        self.root.update()
                        self.assertEqual(dialog.entry.cget("show"), "*" if secret else "")
                        for button in (dialog.confirm_button, dialog.cancel_button):
                            self.assertTrue(button.winfo_ismapped())
                            self.assertGreaterEqual(button.winfo_height(), button.winfo_reqheight())
                            self.assertGreaterEqual(button.winfo_width(), button.winfo_reqwidth())
                            right = button.winfo_rootx() - dialog.winfo_rootx() + button.winfo_width()
                            bottom = button.winfo_rooty() - dialog.winfo_rooty() + button.winfo_height()
                            self.assertLessEqual(right + 10, dialog.winfo_width())
                            self.assertLessEqual(bottom + 10, dialog.winfo_height())
                            self.assertGreater(button.winfo_rooty(), dialog.entry.winfo_rooty()
                                               + dialog.entry.winfo_height())
                    finally:
                        dialog.destroy()

    def test_input_buttons_submit_and_cancel(self):
        for confirm in (True, False):
            dialog = InputDialog(self.root, "DeepSeek API Key", "输入密钥", "验证并继续", secret=True)
            dialog.attributes("-alpha", 0)
            dialog.entry.insert(0, "sample-input")
            button = dialog.confirm_button if confirm else dialog.cancel_button
            dialog.after(120, button.invoke)
            self.assertEqual(dialog.ask(), "sample-input" if confirm else None)
