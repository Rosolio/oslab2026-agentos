"""Tkinter desktop interface for submitting and monitoring AgentOS tasks."""

import os
import queue
import threading
import tkinter as tk
from tkinter import filedialog, messagebox, ttk
from tkinter.scrolledtext import ScrolledText

from . import config
from .model import build_model
from .pdf import hash_file
from .runtime import AgentRuntime
from .scheduler import Scheduler
from .store import Store
from .tools import ToolRuntime


STATUS_LABELS = {
    "queued": "待处理",
    "running": "运行中",
    "retry_wait": "等待重试",
    "done": "完成",
    "failed": "失败",
}

STAGE_LABELS = {
    "extract": "提取文本",
    "summarize": "生成摘要",
    "questions": "生成复习题",
    "write": "写入报告",
    "done": "已完成",
}


class AgentOSApp:
    def __init__(self, root):
        self.root = root
        self.root.title("AgentOS 课程资料整理")
        self.root.geometry("1120x740")
        self.root.minsize(850, 560)

        self.store = Store(config.DB_PATH)
        self.ui_events = queue.Queue()
        self.worker = None
        self.selected_task_id = None
        self.visible_event_ids = ()

        self._configure_style()
        self._build_layout()
        self._refresh_tasks()
        self.root.after(250, self._drain_ui_events)
        self.root.after(1200, self._auto_refresh)
        self.root.protocol("WM_DELETE_WINDOW", self._close)

    def _configure_style(self):
        style = ttk.Style(self.root)
        if "vista" in style.theme_names():
            style.theme_use("vista")
        style.configure("Treeview", rowheight=28, font=("Microsoft YaHei UI", 9))
        style.configure(
            "Treeview.Heading", font=("Microsoft YaHei UI", 9, "bold")
        )
        style.configure("Toolbar.TButton", padding=(12, 7))

    def _build_layout(self):
        self.root.columnconfigure(0, weight=1)
        self.root.rowconfigure(1, weight=1)

        toolbar = ttk.Frame(self.root, padding=(14, 12, 14, 8))
        toolbar.grid(row=0, column=0, sticky="ew")
        toolbar.columnconfigure(5, weight=1)

        self.add_button = ttk.Button(
            toolbar,
            text="添加资料",
            style="Toolbar.TButton",
            command=self._choose_files,
        )
        self.add_button.grid(row=0, column=0, padx=(0, 8))

        self.run_button = ttk.Button(
            toolbar,
            text="处理队列",
            style="Toolbar.TButton",
            command=self._run_queue,
        )
        self.run_button.grid(row=0, column=1, padx=(0, 8))

        ttk.Button(
            toolbar,
            text="查看报告",
            style="Toolbar.TButton",
            command=self._open_report,
        ).grid(row=0, column=2, padx=(0, 8))

        ttk.Button(
            toolbar,
            text="删除任务",
            style="Toolbar.TButton",
            command=self._delete_selected_task,
        ).grid(row=0, column=3, padx=(0, 8))

        ttk.Button(
            toolbar,
            text="刷新",
            style="Toolbar.TButton",
            command=self._refresh_tasks,
        ).grid(row=0, column=4)

        self.activity = tk.StringVar(value="就绪")
        ttk.Label(toolbar, textvariable=self.activity, anchor="e").grid(
            row=0, column=5, sticky="e", padx=(12, 0)
        )

        content = ttk.Frame(self.root, padding=(14, 0, 14, 10))
        content.grid(row=1, column=0, sticky="nsew")
        content.columnconfigure(0, weight=1)
        content.rowconfigure(1, weight=3)
        content.rowconfigure(4, weight=2)

        ttk.Label(content, text="任务", font=("Microsoft YaHei UI", 11, "bold")).grid(
            row=0, column=0, sticky="w", pady=(2, 7)
        )

        table_frame = ttk.Frame(content)
        table_frame.grid(row=1, column=0, sticky="nsew")
        table_frame.columnconfigure(0, weight=1)
        table_frame.rowconfigure(0, weight=1)

        columns = ("id", "title", "status", "stage", "summary", "questions", "retry")
        self.tasks = ttk.Treeview(
            table_frame,
            columns=columns,
            show="headings",
            selectmode="browse",
        )
        headings = {
            "id": ("编号", 58, "center"),
            "title": ("资料", 300, "w"),
            "status": ("状态", 95, "center"),
            "stage": ("阶段", 110, "center"),
            "summary": ("摘要进度", 105, "center"),
            "questions": ("复习题进度", 110, "center"),
            "retry": ("模型失败/任务重试", 145, "center"),
        }
        for key, (label, width, anchor) in headings.items():
            self.tasks.heading(key, text=label)
            self.tasks.column(key, width=width, minwidth=48, anchor=anchor)

        scrollbar = ttk.Scrollbar(
            table_frame, orient="vertical", command=self.tasks.yview
        )
        self.tasks.configure(yscrollcommand=scrollbar.set)
        self.tasks.grid(row=0, column=0, sticky="nsew")
        scrollbar.grid(row=0, column=1, sticky="ns")
        self.tasks.bind("<<TreeviewSelect>>", self._on_task_selected)
        self.tasks.bind("<Double-1>", lambda _event: self._open_report())

        ttk.Separator(content).grid(row=2, column=0, sticky="ew", pady=12)
        ttk.Label(
            content, text="运行日志", font=("Microsoft YaHei UI", 11, "bold")
        ).grid(row=3, column=0, sticky="w", pady=(0, 7))

        self.log_view = ScrolledText(
            content,
            height=9,
            wrap="word",
            font=("Consolas", 9),
            state="disabled",
            borderwidth=1,
            relief="solid",
        )
        self.log_view.grid(row=4, column=0, sticky="nsew")

        footer = ttk.Frame(self.root, padding=(14, 0, 14, 10))
        footer.grid(row=2, column=0, sticky="ew")
        ttk.Label(
            footer,
            text=(
                f"状态库  {os.path.basename(config.DB_PATH)}    "
                f"报告目录  {os.path.basename(os.path.normpath(config.WORK_DIR))}"
            ),
            foreground="#5A6675",
        ).pack(side="left", fill="x", expand=True)

    def _choose_files(self):
        paths = filedialog.askopenfilenames(
            parent=self.root,
            title="选择课程资料",
            filetypes=(
                ("课程资料", "*.pdf *.txt *.md"),
                ("PDF", "*.pdf"),
                ("文本文件", "*.txt *.md"),
            ),
        )
        if not paths:
            return

        added = 0
        duplicates = 0
        for selected_path in paths:
            path = os.path.abspath(selected_path)
            try:
                content_hash = hash_file(path)
                task, created = self.store.add_task(
                    path,
                    os.path.splitext(os.path.basename(path))[0],
                    content_hash,
                )
            except OSError as exc:
                messagebox.showerror(
                    "无法提交资料", f"读取文件失败\n{path}\n\n{exc}", parent=self.root
                )
                continue
            if created:
                added += 1
                self.activity.set(f"已加入任务 #{task['id']}")
            else:
                duplicates += 1

        self._refresh_tasks()
        if duplicates:
            self.activity.set(f"新增 {added} 项，重复内容 {duplicates} 项已跳过")
        elif added:
            self.activity.set(f"已新增 {added} 项")

    def _run_queue(self):
        if self.worker and self.worker.is_alive():
            return

        self.run_button.configure(state="disabled")
        self.activity.set("正在处理队列")
        self.worker = threading.Thread(target=self._run_queue_worker, daemon=True)
        self.worker.start()

    def _run_queue_worker(self):
        worker_store = None
        try:
            worker_store = Store(config.DB_PATH)
            runtime = AgentRuntime(
                worker_store, ToolRuntime(worker_store, build_model())
            )
            executed = Scheduler(worker_store, runtime).run()
            self.ui_events.put(("complete", executed))
        except Exception as exc:  # noqa: BLE001 - surface worker failures in the UI
            self.ui_events.put(("error", str(exc)))
        finally:
            if worker_store is not None:
                worker_store.close()

    def _drain_ui_events(self):
        try:
            while True:
                event, value = self.ui_events.get_nowait()
                if event == "complete":
                    self.activity.set(f"本轮执行 {value} 次任务运行")
                    self.run_button.configure(state="normal")
                    self._refresh_tasks()
                elif event == "error":
                    self.activity.set("调度发生错误")
                    self.run_button.configure(state="normal")
                    messagebox.showerror("调度错误", value, parent=self.root)
        except queue.Empty:
            pass
        self.root.after(250, self._drain_ui_events)

    def _refresh_tasks(self):
        selected = self._selected_task_id()
        tasks = self.store.list_tasks()
        current_ids = {str(task["id"]) for task in tasks}
        for item_id in self.tasks.get_children():
            if item_id not in current_ids:
                self.tasks.delete(item_id)

        for task in tasks:
            progress = self.store.chunk_progress(task["id"])
            summary = (
                f"{progress['summarized']}/{progress['total']}"
                if progress["total"]
                else "-"
            )
            questions = (
                f"{progress['questioned']}/{progress['total']}"
                if progress["total"]
                else "-"
            )
            values = (
                task["id"],
                task["title"],
                STATUS_LABELS.get(task["status"], task["status"]),
                STAGE_LABELS.get(task["stage"], task["stage"]),
                summary,
                questions,
                f"{task['retry_count']}/{task['retry_round']}",
            )
            item_id = str(task["id"])
            if self.tasks.exists(item_id):
                self.tasks.item(item_id, values=values)
            else:
                self.tasks.insert("", "end", iid=item_id, values=values)

        if selected and self.tasks.exists(str(selected)):
            self.tasks.selection_set(str(selected))
        if selected:
            self._show_task_events(selected)

    def _auto_refresh(self):
        self._refresh_tasks()
        self.root.after(1200, self._auto_refresh)

    def _selected_task_id(self):
        selection = self.tasks.selection()
        return int(selection[0]) if selection else None

    def _on_task_selected(self, _event=None):
        task_id = self._selected_task_id()
        if task_id is not None:
            self._show_task_events(task_id)

    def _show_task_events(self, task_id: int):
        events = self.store.list_events(task_id=task_id, limit=100)
        event_ids = tuple(event["id"] for event in events)
        if self.selected_task_id == task_id and event_ids == self.visible_event_ids:
            return

        self.selected_task_id = task_id
        self.visible_event_ids = event_ids
        lines = []
        for event in reversed(events):
            timestamp = event["created_at"].replace("T", " ")
            lines.append(
                f"{timestamp}  {event['level'].upper():<5}  {event['message']}"
            )
        task = self.store.get_task(task_id)
        if task and task["error"]:
            lines.append(f"\n错误信息  {task['error']}")

        self.log_view.configure(state="normal")
        self.log_view.delete("1.0", "end")
        self.log_view.insert("1.0", "\n".join(lines) or "该任务暂无运行日志。")
        self.log_view.configure(state="disabled")

    def _open_report(self):
        task_id = self._selected_task_id()
        if task_id is None:
            messagebox.showinfo("查看报告", "请先选择一个任务。", parent=self.root)
            return
        task = self.store.get_task(task_id)
        if not task or not task["result_path"]:
            messagebox.showinfo(
                "查看报告", "该任务还没有生成报告。", parent=self.root
            )
            return
        try:
            with open(task["result_path"], "r", encoding="utf-8") as report:
                content = report.read()
        except OSError as exc:
            messagebox.showerror("无法打开报告", str(exc), parent=self.root)
            return

        window = tk.Toplevel(self.root)
        window.title(f"任务 #{task_id} 报告 - {task['title']}")
        window.geometry("820x640")
        window.minsize(600, 400)
        view = ScrolledText(window, wrap="word", font=("Microsoft YaHei UI", 10))
        view.pack(fill="both", expand=True, padx=12, pady=12)
        view.insert("1.0", content)
        view.configure(state="disabled")

    def _delete_selected_task(self):
        task_id = self._selected_task_id()
        if task_id is None:
            messagebox.showinfo("删除任务", "请先选择一个任务。", parent=self.root)
            return
        task = self.store.get_task(task_id)
        if task is None:
            self._refresh_tasks()
            return
        if not messagebox.askyesno(
            "确认删除",
            f"删除任务 #{task_id}？任务状态、分块、检查点和运行日志会删除。\n"
            "已生成的报告文件会保留。",
            parent=self.root,
        ):
            return
        try:
            self.store.delete_task(task_id)
        except ValueError as exc:
            messagebox.showerror("无法删除任务", str(exc), parent=self.root)
            return

        self.selected_task_id = None
        self.visible_event_ids = ()
        self.log_view.configure(state="normal")
        self.log_view.delete("1.0", "end")
        self.log_view.configure(state="disabled")
        self.activity.set(f"已删除任务 #{task_id}")
        self._refresh_tasks()

    def _close(self):
        self.store.close()
        self.root.destroy()


def launch():
    root = tk.Tk()
    AgentOSApp(root)
    root.mainloop()
