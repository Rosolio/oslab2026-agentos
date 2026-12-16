"""GUI 决策窗口。验证密钥时不占用调度线程，也不提前提交审批。"""

import queue
import threading
import tkinter as tk
from tkinter import messagebox, ttk
from tkinter.scrolledtext import ScrolledText

from . import views
from .model import DeepSeekAuthError, DeepSeekModel


TITLES = {
    "approval": "是否允许发送这份资料？",
    "uncertain": "上次调用结果未知，是否重新发送？",
    "budget_wait": "预算不足，任务已暂停",
    "verify": "报告内容有变化，请选择保存方式",
}


def validate_key(result, key, model_id):
    """仅验证访问权限，不携带文档。调用方丢弃队列即可取消后续操作。"""
    try:
        model = DeepSeekModel(key, model_id=model_id)
        model.validate_credentials()
    except Exception as exc:
        # 不将网络库异常原文（可能含请求头）放入界面、数据库或日志。
        reason = ("密钥无效或没有权限，请重新输入。" if isinstance(exc, DeepSeekAuthError)
                  else "验证失败，请检查网络和密钥后重试。")
        result.put((None, reason))
    else:
        result.put((model, ""))


class InputDialog(tk.Toplevel):
    """按控件实际尺寸布局，避免字体或显示缩放增大时挤掉操作栏。"""

    def __init__(self, parent, title, prompt, confirm, *, secret=False, initial=""):
        super().__init__(parent)
        self.withdraw()
        self.title(title)
        if parent.winfo_viewable():
            self.transient(parent)
        self.result = None
        self.protocol("WM_DELETE_WINDOW", self.cancel)
        self.bind("<Escape>", self.cancel)
        self.bind("<Return>", self.accept)
        self.bind("<KP_Enter>", self.accept)

        self.columnconfigure(0, weight=1)
        self.rowconfigure(0, weight=1)
        body = ttk.Frame(self, padding=(22, 18, 22, 0))
        body.grid(row=0, column=0, sticky="nsew")
        body.columnconfigure(0, weight=1)
        ttk.Label(body, text=prompt, wraplength=420, justify="left",
                  font=("Microsoft YaHei UI", 10)).grid(row=0, column=0, sticky="w")
        self.entry = ttk.Entry(body, width=36, font=("Microsoft YaHei UI", 11),
                               show="*" if secret else "")
        self.entry.grid(row=1, column=0, sticky="ew", pady=(12, 0), ipady=5)
        if initial:
            self.entry.insert(0, initial)
            self.entry.selection_range(0, "end")

        bar = ttk.Frame(self, padding=(22, 18))
        bar.grid(row=1, column=0, sticky="ew")
        bar.columnconfigure(0, weight=1)
        self.cancel_button = ttk.Button(bar, text="取消", command=self.cancel,
                                        style="Secondary.TButton")
        self.cancel_button.grid(row=0, column=1, padx=(0, 10))
        self.confirm_button = ttk.Button(bar, text=confirm, command=self.accept,
                                         style="Primary.TButton")
        self.confirm_button.grid(row=0, column=2)

        # 只指定位置，让 Tk 按内容确定客户区大小。底部按钮和留白均计入最小尺寸。
        self.update_idletasks()
        width = max(440, self.winfo_reqwidth())
        height = self.winfo_reqheight()
        self.minsize(width, height)
        x = parent.winfo_rootx() + (parent.winfo_width() - width) // 2
        y = parent.winfo_rooty() + (parent.winfo_height() - height) // 2
        x = max(0, min(x, self.winfo_screenwidth() - width - 20))
        y = max(0, min(y, self.winfo_screenheight() - height - 90))
        self.geometry(f"+{x}+{y}")

    def accept(self, event=None):
        self.result = self.entry.get()
        self.cancel()

    def cancel(self, event=None):
        self.entry.delete(0, "end")
        self.destroy()

    def ask(self):
        self.deiconify()
        self.wait_visibility()
        self.grab_set()
        self.entry.focus_set()
        self.wait_window()
        return self.result


class ReviewWindow(tk.Toplevel):
    def __init__(self, app, task):
        super().__init__(app.root)
        self.app = app
        self.tid = task["id"]
        self.rid = task["review_id"]
        self.status = task["status"]
        self.session = app.session
        self.validation_job = None
        self.buttons = {}
        self.validation = None
        self.title(f"任务 #{self.tid} · 操作明细与审批")
        self.geometry("820x560")
        self.minsize(730, 450)
        self.configure(bg="#F3F6FA")
        self.transient(app.root)
        self.protocol("WM_DELETE_WINDOW", self.dismiss)
        self.bind("<Escape>", lambda event: self.dismiss())

        title = TITLES.get(self.status, "操作明细")
        header = tk.Frame(self, bg="#14263F", padx=22, pady=16)
        header.pack(fill="x")
        tk.Label(header, text=title, bg="#14263F", fg="#FFFFFF",
                 font=("Microsoft YaHei UI", 15, "bold")).pack(anchor="w")
        tk.Label(header, text=f"#{self.tid}    {task['title']}", anchor="w",
                 bg="#14263F", fg="#C7DCF6", font=("Microsoft YaHei UI", 10)).pack(fill="x")
        bar = ttk.Frame(self, padding=(16, 12))
        bar.pack(side="bottom", fill="x")
        self.hint = tk.StringVar()
        ttk.Label(self, textvariable=self.hint, foreground="#954908", wraplength=690).pack(
            side="bottom", anchor="w", padx=20, pady=(4, 0))

        panel = ttk.Frame(self, padding=(20, 12))
        panel.pack(fill="both", expand=True)
        review = app.store.operation(self.rid) if self.rid else None
        model = review["model"] if review else None
        if self.status in ("approval", "uncertain"):
            p = app.store.chunk_progress(self.tid)
            count = 2 * p["total"] - p["summarized"] - p["questioned"]
            ttk.Label(panel, text=f"{model}    ·    共 {p['total']} 块    ·    预计还需调用 {count} 次",
                      font=("Microsoft YaHei UI", 11, "bold")).pack(anchor="w")
            message = ("将发送提取出的文本，可能产生费用。重试另计。"
                       if self.status == "approval" else task["error"])
            if self.status == "approval" and "拒绝了当前密钥" in task["error"]:
                message += "  上次密钥已失效。"
            ttk.Label(panel, text=message, foreground="#964900", wraplength=680).pack(
                anchor="w", pady=(4, 5))
        elif task["error"]:
            ttk.Label(panel, text=task["error"], foreground="#964900", wraplength=680).pack(
                anchor="w", pady=5)

        remaining = (f"剩余预算    {task['call_limit'] - task['calls']} 次调用     "
                     f"{max(0, task['time_limit'] - task['elapsed']):.1f} 秒     "
                     f"{max(0, task['token_limit'] - task['tokens']):,} 在线 Token")
        ttk.Label(panel, text=remaining, foreground="#174C9F",
                  font=("Microsoft YaHei UI", 10, "bold")).pack(anchor="w", pady=6)
        view = ScrolledText(panel, wrap="word", font=("Microsoft YaHei UI", 9),
                            relief="flat", padx=10, pady=8, height=6)
        view.pack(fill="both", expand=True)
        view.insert("end", views.details(app.store, task, cli=False))
        if self.status not in TITLES:
            view.see("end")
        view.configure(state="disabled")

        def button(action, label, style="Secondary"):
            widget = ttk.Button(bar, text=label, style=style + ".TButton",
                                command=lambda: self.decide(action))
            widget.pack(side="left", padx=3)
            self.buttons[action] = widget

        if self.status in ("approval", "uncertain"):
            if app.online_name() == model:
                button("approve", "确认重发" if self.status == "uncertain" else "批准并继续", "Primary")
                if self.session:
                    self.hint.set("本次会话已验证密钥。" if self.session.current()
                                  else "批准后验证 DeepSeek 密钥，改用本地无需密钥。")
            else:
                self.hint.set("当前模型与待审批模型不同。请用对应模型启动 GUI，或改用本地。")
            button("local", "改用本地")
            button("reject", "拒绝", "Danger")
        elif self.status == "verify":
            button("save-as", "保留并另存", "Primary")
            button("overwrite", "批准覆盖", "Danger")
            button("reject", "拒绝", "Danger")
        if self.status in ("budget_wait", "queued", "approval", "uncertain"):
            button("budget", "追加预算", "Primary" if self.status == "budget_wait" else "Secondary")
        ttk.Button(bar, text="稍后处理" if self.status in TITLES else "关闭",
                   command=self.dismiss, style="Secondary.TButton").pack(side="right")
        self.update_idletasks()
        self.minsize(max(730, bar.winfo_reqwidth()), 450)
        self.lift()

    def destroy(self):
        if self.validation_job:
            self.after_cancel(self.validation_job)
        self.validation = None
        super().destroy()

    def dismiss(self):
        self.destroy()
        self.app.dialog = None
        self.app.schedule_refresh()

    def decide(self, action):
        if self.validation is not None:
            return
        current = self.app.store.get_task(self.tid)
        if not current or (current["status"], current["review_id"]) != (self.status, self.rid):
            self.hint.set("任务已变化，请关闭窗口后重新查看。")
            return
        if action == "budget":
            entry = InputDialog(self, "追加预算", "依次输入追加的次数、秒数和 Token，用空格分隔。",
                                "确认追加", initial="20 120 20000").ask()
            if not entry:
                return
            try:
                calls, seconds, tokens = map(int, entry.split())
            except ValueError:
                self.hint.set("请输入三个非负整数，用空格分隔。")
                return
            self.commit(action, calls=calls, seconds=seconds, tokens=tokens)
            return
        if action == "approve" and self.session and not self.session.current():
            key = self.session.environment_key()
            if not key:
                key = InputDialog(self, "DeepSeek API Key",
                                  "请输入 DeepSeek API Key。验证后仅在本次窗口打开期间使用。",
                                  "验证并继续", secret=True).ask()
            if not key or not key.strip():
                self.hint.set("已取消输入。任务仍待审批，未发送文本。")
                return
            self.validation = queue.Queue()
            self.hint.set("正在验证密钥，尚未发送文档。选择“稍后处理”可取消。")
            for btn in self.buttons.values():
                btn.configure(state="disabled")
            threading.Thread(target=validate_key, args=(self.validation, key.strip(), self.session.model_id),
                             daemon=True).start()
            self.validation_job = self.after(100, self.check_validation)
            return
        if action in ("overwrite", "reject"):
            prompt = "确认覆盖已核验的文件版本？" if action == "overwrite" else "确认拒绝并结束该任务？"
            if not messagebox.askyesno("确认操作", prompt, parent=self):
                return
        self.commit(action)

    def check_validation(self):
        self.validation_job = None
        if self.validation is None:
            return
        try:
            model, error = self.validation.get_nowait()
        except queue.Empty:
            self.validation_job = self.after(100, self.check_validation)
            return
        self.validation = None
        for btn in self.buttons.values():
            btn.configure(state="normal")
        if error:
            self.session.clear()
            self.hint.set(error + "  任务仍待审批，未发送文本。")
            return
        self.commit("approve", verified=model)

    def commit(self, action, verified=None, **kwargs):
        store = self.app.store
        try:
            with store.atomic():
                store.decide(self.tid, action, review_id=self.rid, **kwargs)
                if verified:
                    self.session.set_verified(verified)
                queued = store.get_task(self.tid)["status"] == "queued"
        except (ValueError, OverflowError) as exc:
            self.hint.set(str(exc))
            return
        if action == "budget" and self.status in ("approval", "uncertain"):
            self.app.notified.discard(self.rid)
        self.dismiss()
        if queued and self.status != "queued":
            self.app.resume_queue()
        else:
            self.app.activity.set(f"任务 #{self.tid} 已更新")
