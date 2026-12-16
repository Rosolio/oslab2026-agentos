"""Tkinter desktop interface for submitting and monitoring AgentOS tasks."""

import os
import queue
import threading
import tkinter as tk
from tkinter import filedialog, messagebox, ttk
from tkinter.scrolledtext import ScrolledText

from . import config
from .model import DeepSeekSession, build_model
from .reviews import ReviewWindow, TITLES
from .pdf import hash_file
from .runtime import AgentRuntime
from .scheduler import Scheduler
from .store import Store
from .tools import ToolRuntime


STATUS_LABELS = {
    "blocked": "等待模型",
    "approval": "待外发审批",
    "verify": "报告待核验",
    "budget_wait": "预算不足",
    "uncertain": "待确认重发",
    "rejected": "已拒绝",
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
        self.root.geometry("1240x820")
        self.root.minsize(960, 640)

        self.store = Store(config.DB_PATH)
        self.ui_events = queue.Queue()
        self.worker = None
        self.resume_requested = False
        self.dialog = None
        self.notified = set()
        self.backend = os.environ.get("AGENTOS_MODEL", "local").lower()
        self.session = DeepSeekSession() if self.backend == "deepseek" else None
        self.selected_task_id = None
        self.visible_event_ids = ()
        self.metric_vars = {
            key: tk.StringVar(value="0")
            for key in ("all", "active", "done", "failed")
        }
        self.log_title = tk.StringVar(value="任务运行记录")

        self._configure_style()
        self._build_layout()
        self._refresh_tasks()
        self.refresh_job = None
        self.event_job = self.root.after(150, self._drain_ui_events)
        self.poll_job = self.root.after(1200, self._auto_refresh)
        self.root.protocol("WM_DELETE_WINDOW", self._close)

    def _configure_style(self):
        style = ttk.Style(self.root)
        if "clam" in style.theme_names():
            style.theme_use("clam")
        self.root.configure(bg="#F3F6FA")
        style.configure("TFrame", background="#F3F6FA")
        style.configure("Card.TFrame", background="#FFFFFF", borderwidth=1,
                        relief="solid", bordercolor="#E3E9F1")
        style.configure("TLabel", background="#F3F6FA", foreground="#243247",
                        font=("Microsoft YaHei UI", 9))
        style.configure("Card.TLabel", background="#FFFFFF", foreground="#243247",
                        font=("Microsoft YaHei UI", 9))
        style.configure("Section.TLabel", background="#FFFFFF", foreground="#17263C",
                        font=("Microsoft YaHei UI", 11, "bold"))
        style.configure("Muted.TLabel", background="#FFFFFF", foreground="#7A8798",
                        font=("Microsoft YaHei UI", 9))
        style.configure("Treeview", rowheight=34, font=("Microsoft YaHei UI", 9),
                        background="#FFFFFF", fieldbackground="#FFFFFF",
                        foreground="#27364A", borderwidth=0)
        style.configure(
            "Treeview.Heading", font=("Microsoft YaHei UI", 9, "bold"),
            background="#F1F5F9", foreground="#58677A", padding=(8, 10),
        )
        style.map("Treeview", background=[("selected", "#DDEBFF")],
                  foreground=[("selected", "#173B69")])
        style.map("Treeview.Heading", background=[("active", "#E8EEF6")])
        style.configure("Toolbar.TButton", padding=(13, 9), font=("Microsoft YaHei UI", 9))
        style.configure("Primary.TButton", padding=(15, 9), font=("Microsoft YaHei UI", 9, "bold"),
                        background="#2563EB", foreground="#FFFFFF", borderwidth=0)
        style.map("Primary.TButton", background=[("active", "#1D4ED8"),
                                                   ("disabled", "#AABBD4")],
                  foreground=[("disabled", "#F4F7FB")])
        style.configure("Secondary.TButton", padding=(12, 9), background="#FFFFFF",
                        foreground="#34445A", bordercolor="#D9E1EB")
        style.map("Secondary.TButton", background=[("active", "#F0F5FB")])
        style.configure("Danger.TButton", padding=(12, 9), background="#FFFFFF",
                        foreground="#B54747", bordercolor="#E8D9D9")
        style.map("Danger.TButton", background=[("active", "#FFF1F1")])

    def _build_layout(self):
        self.root.columnconfigure(0, weight=1)
        self.root.rowconfigure(3, weight=1)

        hero = tk.Frame(self.root, bg="#14263F", height=106)
        hero.grid(row=0, column=0, sticky="ew")
        hero.grid_propagate(False)
        hero.columnconfigure(0, weight=1)
        tk.Label(hero, text="AgentOS", bg="#14263F", fg="#FFFFFF",
                 font=("Segoe UI", 22, "bold")).grid(row=0, column=0, sticky="sw",
                                                       padx=24, pady=(18, 0))
        tk.Label(hero, text="课程资料整理与任务调度", bg="#14263F", fg="#B9C8DB",
                 font=("Microsoft YaHei UI", 10)).grid(row=1, column=0, sticky="nw",
                                                         padx=26, pady=(1, 15))
        tk.Label(hero, text=f"模型  {os.getenv('AGENTOS_MODEL', 'local')}   ·   并发上限 {config.CONCURRENCY}", bg="#203754", fg="#D5E2F1",
                 font=("Microsoft YaHei UI", 9), padx=13, pady=7).grid(
                     row=0, column=1, rowspan=2, sticky="e", padx=24)

        toolbar = ttk.Frame(self.root, style="Card.TFrame", padding=(16, 12))
        toolbar.grid(row=1, column=0, sticky="ew", padx=18, pady=(14, 10))
        toolbar.columnconfigure(5, weight=1)
        self.add_button = ttk.Button(toolbar, text="＋  添加资料", style="Primary.TButton",
                                     command=self._choose_files)
        self.add_button.grid(row=0, column=0, padx=(0, 8))
        self.run_button = ttk.Button(toolbar, text="▶  处理队列", style="Secondary.TButton",
                                     command=self._run_queue)
        self.run_button.grid(row=0, column=1, padx=(0, 8))
        ttk.Button(toolbar, text="▤  查看报告", style="Secondary.TButton",
                   command=self._open_report).grid(row=0, column=2, padx=(0, 8))
        ttk.Button(toolbar, text="删除任务", style="Danger.TButton",
                   command=self._delete_selected_task).grid(row=0, column=3, padx=(0, 8))
        ttk.Button(toolbar, text="刷新", style="Secondary.TButton",
                   command=self._refresh_tasks).grid(row=0, column=4)
        self.activity = tk.StringVar(value="就绪")
        ttk.Label(toolbar, textvariable=self.activity, style="Muted.TLabel", anchor="e").grid(
            row=0, column=5, sticky="e", padx=(12, 2))

        metrics = ttk.Frame(self.root, padding=(18, 0))
        metrics.grid(row=2, column=0, sticky="ew", pady=(0, 12))
        for column in range(4):
            metrics.columnconfigure(column, weight=1, uniform="metric")
        self._metric_card(metrics, 0, "全部任务", self.metric_vars["all"], "#2563EB")
        self._metric_card(metrics, 1, "处理中", self.metric_vars["active"], "#D28A22")
        self._metric_card(metrics, 2, "已完成", self.metric_vars["done"], "#23856D")
        self._metric_card(metrics, 3, "失败", self.metric_vars["failed"], "#C34D4D")

        content = ttk.Panedwindow(self.root, orient="vertical")
        content.grid(row=3, column=0, sticky="nsew", padx=18, pady=(0, 12))

        task_card = ttk.Frame(content, style="Card.TFrame", padding=(14, 12))
        task_card.columnconfigure(0, weight=1)
        task_card.rowconfigure(1, weight=1)
        title_row = ttk.Frame(task_card, style="Card.TFrame")
        title_row.grid(row=0, column=0, sticky="ew", pady=(0, 9))
        title_row.columnconfigure(0, weight=1)
        ttk.Label(title_row, text="任务队列", style="Section.TLabel").grid(row=0, column=0, sticky="w")
        self.attention = tk.StringVar()
        ttk.Label(title_row, textvariable=self.attention, style="Muted.TLabel").grid(
            row=0, column=1, sticky="e", padx=12)
        ttk.Button(title_row, text="操作明细与审批", style="Primary.TButton",
                   command=self._inspect).grid(row=0, column=2, sticky="e")

        table_frame = ttk.Frame(task_card, style="Card.TFrame")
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
            "title": ("资料名称", 330, "w"),
            "status": ("状态", 100, "center"),
            "stage": ("当前阶段", 120, "center"),
            "summary": ("摘要进度", 105, "center"),
            "questions": ("复习题进度", 115, "center"),
            "retry": ("调用失败 / 重试", 135, "center"),
        }
        for key, (label, width, anchor) in headings.items():
            self.tasks.heading(key, text=label)
            self.tasks.column(key, width=width, minwidth=56, anchor=anchor,
                              stretch=(key == "title"))
        self.tasks.tag_configure("odd", background="#F8FAFD")
        self.tasks.tag_configure("waiting", background="#FFF4DC", foreground="#894500")

        scrollbar = ttk.Scrollbar(
            table_frame, orient="vertical", command=self.tasks.yview
        )
        self.tasks.configure(yscrollcommand=scrollbar.set)
        self.tasks.grid(row=0, column=0, sticky="nsew")
        scrollbar.grid(row=0, column=1, sticky="ns")
        self.tasks.bind("<<TreeviewSelect>>", self._on_task_selected)
        self.tasks.bind("<Double-1>", self._open_selected)

        log_card = ttk.Frame(content, style="Card.TFrame", padding=(14, 11))
        log_card.columnconfigure(0, weight=1)
        log_card.rowconfigure(1, weight=1)
        ttk.Label(log_card, textvariable=self.log_title, style="Section.TLabel").grid(
            row=0, column=0, sticky="w", pady=(0, 7))

        self.log_view = ScrolledText(
            log_card,
            height=8,
            wrap="word",
            font=("Consolas", 9),
            state="disabled",
            borderwidth=0,
            relief="flat",
            background="#F8FAFD",
            foreground="#34445A",
            insertbackground="#34445A",
            padx=12,
            pady=10,
        )
        self.log_view.grid(row=1, column=0, sticky="nsew")
        self.log_view.tag_configure("info", foreground="#52647A")
        self.log_view.tag_configure("warn", foreground="#A96A14")
        self.log_view.tag_configure("error", foreground="#B33B3B")
        self.log_view.tag_configure("time", foreground="#8996A6")
        self.log_view.configure(state="normal")
        self.log_view.insert("end", "选择一个任务查看运行日志和错误信息。", "info")
        self.log_view.configure(state="disabled")
        content.add(task_card, weight=3)
        content.add(log_card, weight=2)

        footer = ttk.Frame(self.root, padding=(20, 0, 20, 12))
        footer.grid(row=4, column=0, sticky="ew")
        if self.session:
            self.key_status = tk.StringVar()
            self.clear_key = ttk.Button(footer, text="清除会话密钥", command=self._clear_key)
            self.clear_key.pack(side="right")
            ttk.Label(footer, textvariable=self.key_status).pack(side="right", padx=10)
        ttk.Label(
            footer,
            text=(
                f"状态库  {os.path.basename(config.DB_PATH)}    "
                f"报告目录  {os.path.basename(os.path.normpath(config.WORK_DIR))}"
            ),
            foreground="#5A6675",
        ).pack(side="left", fill="x", expand=True)

    def _metric_card(self, parent, column, title, variable, accent):
        card = ttk.Frame(parent, style="Card.TFrame", padding=(14, 10))
        card.grid(row=0, column=column, sticky="ew", padx=(0 if column == 0 else 7, 7))
        card.columnconfigure(1, weight=1)
        tk.Frame(card, bg=accent, width=4, height=38).grid(row=0, column=0, rowspan=2,
                                                          sticky="ns", padx=(0, 12))
        ttk.Label(card, text=title, style="Muted.TLabel").grid(row=0, column=1, sticky="w")
        ttk.Label(card, textvariable=variable, style="Card.TLabel",
                  font=("Segoe UI", 19, "bold"), foreground=accent).grid(
                      row=1, column=1, sticky="w", pady=(1, 0))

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

    def online_name(self):
        if self.session:
            return self.session.name
        if self.backend == "anthropic":
            return "AnthropicModel/" + os.environ.get("AGENTOS_MODEL_ID", "claude-opus-5-5")
        return None

    def _clear_key(self):
        self.session.clear()
        self.activity.set("后续在线请求需重新验证")
        self._refresh_tasks()

    def resume_queue(self):
        # 决策可能恰好发生在调度器退出前。等完成通知后再检查，避免漏唤醒或重复抢锁。
        if self.worker is not None:
            self.resume_requested = True
        else:
            self._run_queue()

    def _run_queue(self):
        if self.worker is not None:
            return
        self.run_button.configure(state="disabled")
        self.activity.set("正在处理队列")
        self.worker = threading.Thread(target=self._run_queue_worker, daemon=True)
        self.worker.start()

    def _run_queue_worker(self):
        worker_store = None
        try:
            worker_store = Store(config.DB_PATH)
            model = self.session or build_model(prompt_for_key=False)
            runtime = AgentRuntime(worker_store, ToolRuntime(worker_store, model))
            executed = Scheduler(worker_store, runtime).run()
            event = ("complete", executed)
        except Exception as exc:
            event = ("error", str(exc))
        finally:
            if worker_store is not None:
                worker_store.close()
        self.ui_events.put(event)

    def _drain_ui_events(self):
        try:
            event, value = self.ui_events.get_nowait()
        except queue.Empty:
            pass
        else:
            self.worker = None
            resume, self.resume_requested = self.resume_requested, False
            self.run_button.configure(state="normal")
            if event == "complete":
                self.activity.set(f"本轮执行 {value} 个时间片")
                self._refresh_tasks()
                if resume and self.store.next_queued():
                    self._run_queue()
            else:
                self.activity.set("调度发生错误")
                messagebox.showerror("调度错误", value, parent=self.root)
        self.event_job = self.root.after(150, self._drain_ui_events)

    def _refresh_tasks(self):
        selected = self._selected_task_id()
        tasks = self.store.list_tasks()
        counts = {status: 0 for status in STATUS_LABELS}
        for task in tasks:
            counts[task["status"]] = counts.get(task["status"], 0) + 1
        self.metric_vars["all"].set(str(len(tasks)))
        self.metric_vars["active"].set(
            str(counts["queued"] + counts["running"] + counts["blocked"] + counts["retry_wait"])
        )
        waiting = [t for t in tasks if t["status"] in TITLES]
        self.attention.set(f"等待模型 {counts['blocked']}    待处理 {len(waiting)}")
        if self.session:
            ready = self.session.current() is not None
            self.key_status.set("DeepSeek 密钥已验证" if ready else "DeepSeek 待验证")
            self.clear_key.configure(state="normal" if ready else "disabled")
        self.metric_vars["done"].set(str(counts["done"]))
        self.metric_vars["failed"].set(str(counts["failed"]))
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
            tags = ("waiting",) if task["status"] in TITLES else (("odd",) if task["id"] % 2 else ())
            if self.tasks.exists(item_id):
                self.tasks.item(item_id, values=values, tags=tags)
            else:
                self.tasks.insert("", "end", iid=item_id, values=values, tags=tags)

        if selected and self.tasks.exists(str(selected)):
            self.tasks.selection_set(str(selected))
        if selected:
            self._show_task_events(selected)

        self.notified.intersection_update(t["review_id"] for t in waiting)
        if self.dialog is None and not self.root.grab_current():
            for task in waiting:
                if task["review_id"] not in self.notified:
                    self._inspect(task["id"])
                    break

    def schedule_refresh(self):
        if self.refresh_job is None:
            self.refresh_job = self.root.after_idle(self._refresh_after_dialog)

    def _refresh_after_dialog(self):
        self.refresh_job = None
        self._refresh_tasks()

    def _auto_refresh(self):
        self._refresh_tasks()
        self.poll_job = self.root.after(1200, self._auto_refresh)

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
        task = self.store.get_task(task_id)
        self.log_title.set(f"任务 #{task_id} 运行记录 · {task['title']}" if task else "任务运行记录")
        for event in reversed(events):
            timestamp = event["created_at"].replace("T", " ")
        self.log_view.configure(state="normal")
        self.log_view.delete("1.0", "end")
        if not events:
            self.log_view.insert("end", "该任务暂无运行记录。", "info")
        for event in reversed(events):
            timestamp = event["created_at"].replace("T", " ")
            level = event["level"].lower()
            line = f"{timestamp}  {level.upper():<5}  {event['message']}\n"
            self.log_view.insert("end", line, level if level in {"warn", "error"} else "info")
        if task and task["error"]:
            self.log_view.insert("end", f"\n状态说明  {task['error']}\n",
                                 "warn" if task["status"] in TITLES else "error")
        self.log_view.see("end")
        self.log_view.configure(state="disabled")

    def _open_selected(self, _event=None):
        task = self.store.get_task(self._selected_task_id())
        if task and task["status"] in TITLES:
            self._inspect()
        else:
            self._open_report()

    def _inspect(self, tid=None):
        if self.dialog is not None:
            self.dialog.deiconify()
            self.dialog.lift()
            return
        tid = tid or self._selected_task_id()
        task = self.store.get_task(tid)
        if not task:
            messagebox.showinfo("操作明细", "请先选中任务。", parent=self.root)
            return
        if task["status"] in TITLES:
            self.notified.add(task["review_id"])
            self.tasks.selection_set(str(tid))
            self.tasks.see(str(tid))
        self.dialog = ReviewWindow(self, task)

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
        self.log_title.set("任务运行记录")
        self.log_view.configure(state="normal")
        self.log_view.delete("1.0", "end")
        self.log_view.insert("end", "选择一个任务查看运行日志和错误信息。", "info")
        self.log_view.configure(state="disabled")
        self.activity.set(f"已删除任务 #{task_id}")
        self._refresh_tasks()

    def _close(self):
        for job in (self.event_job, self.poll_job, self.refresh_job):
            if job:
                self.root.after_cancel(job)
        if self.dialog:
            self.dialog.destroy()
        if self.session:
            self.session.clear()
        self.store.close()
        self.root.destroy()


def launch():
    root = tk.Tk()
    AgentOSApp(root)
    root.mainloop()
