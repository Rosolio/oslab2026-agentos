"""命令行入口。

用法：
    python -m agentos submit <pdf...>   # 提交课程资料
    python -m agentos run [--limit N]   # 启动调度器
    python -m agentos watch <目录>      # 监视目录并自动处理资料
    python -m agentos status            # 查看任务状态
    python -m agentos show <任务号>     # 查看生成报告
    python -m agentos logs [task_id]    # 查看运行日志
    python -m agentos demo              # 一键故障恢复演示
"""

import argparse
import os
import sys
import time

from . import config, views
from .model import DeepSeekModel, build_model
from .pdf import hash_file
from .runtime import AgentRuntime
from .scheduler import Scheduler, SchedulerLockError
from .store import Store
from .tools import ToolRuntime


SUPPORTED_EXTENSIONS = {".pdf", ".txt", ".md"}


def _build_runtime(store):
    return AgentRuntime(store, ToolRuntime(store, build_model()))


def _validate_model(model):
    if isinstance(model, DeepSeekModel):
        print("正在验证 DeepSeek API Key…")
        model.validate_credentials()
        print("DeepSeek API Key 验证通过。")


def cmd_submit(args) -> int:
    store = Store(config.DB_PATH)
    for path in args.paths:
        path = os.path.abspath(path)
        if not os.path.isfile(path):
            print(f"[错误] 文件不存在: {path}")
            continue
        try:
            content_hash = hash_file(path)
        except OSError as exc:
            print(f"[错误] 无法读取文件 {path}: {exc}")
            continue
        task, created = store.add_task(
            path, os.path.splitext(os.path.basename(path))[0], content_hash
        )
        if created:
            print(f"[任务 #{task['id']}] 已入队: {os.path.basename(path)}")
        else:
            print(
                f"[去重] 内容哈希已存在，跳过: {os.path.basename(path)} "
                f"（任务 #{task['id']}，当前状态 {task['status']}）"
            )
    return 0


def cmd_run(args) -> int:
    store = Store(config.DB_PATH)
    try:
        runtime = _build_runtime(store)
        _validate_model(runtime.tools.model)
        scheduler = Scheduler(store, runtime)
        executed = scheduler.run(limit=args.limit)
    except (SchedulerLockError, ValueError, RuntimeError) as exc:
        print(f"[错误] {exc}")
        return 2
    for t in store.list_tasks():
        if t["status"] in ("approval", "budget_wait", "verify", "uncertain", "failed"):
            print(f"#{t['id']} {t['status']}  {views.explain(t)}")
    print(f"调度结束，本次执行 {executed} 个时间片。")
    return 0


def cmd_watch(args) -> int:
    folder = os.path.realpath(args.directory)
    if not os.path.isdir(folder):
        print(f"[错误] 监视目录不存在: {folder}")
        return 2
    if args.interval <= 0:
        print("[错误] --interval 必须大于 0")
        return 2

    store = Store(config.DB_PATH)
    try:
        runtime = _build_runtime(store)
        _validate_model(runtime.tools.model)
        scheduler = Scheduler(store, runtime)
    except (ValueError, RuntimeError) as exc:
        print(f"[错误] {exc}")
        return 2
    observations = {}
    submitted_signatures = {}
    print(f"正在监视目录：{folder}")
    print("检测到稳定的 PDF、TXT 或 Markdown 文件后自动入队。按 Ctrl+C 停止。")

    try:
        while True:
            try:
                entries = list(os.scandir(folder))
            except OSError as exc:
                print(f"[警告] 无法扫描目录：{exc}")
                time.sleep(args.interval)
                continue

            for entry in entries:
                extension = os.path.splitext(entry.name)[1].lower()
                if extension not in SUPPORTED_EXTENSIONS:
                    continue
                try:
                    if not entry.is_file():
                        continue
                    stat = entry.stat()
                except OSError:
                    continue

                path = os.path.abspath(entry.path)
                signature = (stat.st_size, stat.st_mtime_ns)
                previous = observations.get(path)
                stable_scans = previous[1] + 1 if previous and previous[0] == signature else 1
                observations[path] = (signature, stable_scans)
                if stable_scans < 2 or submitted_signatures.get(path) == signature:
                    continue

                try:
                    content_hash = hash_file(path)
                    task, created = store.add_task(
                        path, os.path.splitext(entry.name)[0], content_hash
                    )
                except OSError as exc:
                    print(f"[警告] 暂时无法读取 {entry.name}：{exc}")
                    continue
                submitted_signatures[path] = signature
                if created:
                    print(f"[任务 #{task['id']}] 已入队：{entry.name}")
                else:
                    print(
                        f"[去重] 内容已处理，跳过：{entry.name} "
                        f"（任务 #{task['id']}，状态 {task['status']}）"
                    )

            try:
                scheduler.run(limit=config.CONCURRENCY, wait_for_retry=False)
            except SchedulerLockError as exc:
                print(f"[提示] {exc}")
            time.sleep(args.interval)
    except KeyboardInterrupt:
        print("\n已停止目录监视。")
        return 0


def cmd_status(args) -> int:
    store = Store(config.DB_PATH)
    tasks = store.list_tasks()
    if not tasks:
        print("暂无任务。")
        return 0
    print(f"{'ID':<4}{'状态':<15}{'阶段':<12}{'模型失败/任务重试轮次':<20}{'标题'}")
    print("-" * 88)
    for task in tasks:
        retry_status = f"{task['retry_count']}/{task['retry_round']}"
        print(
            f"{task['id']:<4}{task['status']:<15}{task['stage']:<12}"
            f"{retry_status:<20}{task['title']}"
        )
        progress = store.chunk_progress(task["id"])
        if progress["total"]:
            print(
                f"     分块进度：摘要 {progress['summarized']}/{progress['total']}，"
                f"复习题 {progress['questioned']}/{progress['total']}"
            )
        if task["retry_at"]:
            print(f"     计划重试：{task['retry_at']}")
        print("     " + views.quota(task))
        if task["error"]:
            print("     " + views.explain(task))
        if task["result_path"]:
            print(f"     报告：{task['result_path']}")
    return 0


def cmd_show(args) -> int:
    store = Store(config.DB_PATH)
    task = store.get_task(args.task_id)
    if task is None:
        print(f"[错误] 找不到任务 #{args.task_id}")
        return 1
    if not task["result_path"]:
        print(f"任务 #{args.task_id} 尚无报告，当前状态：{task['status']}")
        return 1
    try:
        with open(task["result_path"], "r", encoding="utf-8") as report:
            sys.stdout.write(report.read())
    except OSError as exc:
        print(f"[错误] 无法读取报告 {task['result_path']}: {exc}")
        return 1
    return 0


def cmd_delete(args) -> int:
    store = Store(config.DB_PATH)
    try:
        task = store.delete_task(args.task_id)
    except ValueError as exc:
        print(f"[错误] {exc}")
        return 1
    if task is None:
        print(f"[错误] 找不到任务 #{args.task_id}")
        return 1
    print(f"已删除任务 #{args.task_id} 及其状态、分块、检查点和日志。")
    if task["result_path"]:
        print(f"已生成的报告文件保留在：{task['result_path']}")
    return 0


def cmd_logs(args) -> int:
    store = Store(config.DB_PATH)
    events = store.list_events(task_id=args.task_id, limit=args.limit)
    for event in reversed(events):
        task = f"#{event['task_id']}" if event["task_id"] else "-"
        print(f"{event['created_at']}  {task:<4} {event['level']:<5} {event['message']}")
    return 0


def cmd_control(args):
    store = Store(config.DB_PATH)
    try:
        task = store.get_task(args.task_id)
        if not task:
            raise ValueError("找不到任务")
        if args.cmd == "ops":
            print(views.details(store, task))
        else:
            store.decide(args.task_id, args.cmd, review_id=getattr(args, "review", None),
                         calls=getattr(args, "calls", 0), seconds=getattr(args, "seconds", 0),
                         tokens=getattr(args, "tokens", 0))
            print("当前状态", store.get_task(args.task_id)["status"], "。用 run 继续调度。")
        return 0
    except (ValueError, OverflowError) as exc:
        print(f"[错误] {exc}")
        return 2
    finally:
        store.close()


def cmd_demo(args) -> int:
    from .demo import run_demo

    return run_demo()


def cmd_gui(args) -> int:
    try:
        from .gui import launch
    except ImportError as exc:
        print(f"[错误] 无法加载桌面界面：{exc}")
        return 1
    launch()
    return 0


def build_parser():
    parser = argparse.ArgumentParser(
        prog="agentos", description="可恢复 AgentOS：课程资料整理原型"
    )
    sub = parser.add_subparsers(dest="cmd", required=True)

    submit = sub.add_parser("submit", help="提交课程资料")
    submit.add_argument("paths", nargs="+")
    submit.set_defaults(func=cmd_submit)

    run = sub.add_parser("run", help="启动调度器并执行队列")
    run.add_argument("--limit", type=int, default=None, help="本次最多执行的时间片数")
    run.set_defaults(func=cmd_run)

    watch = sub.add_parser("watch", help="监视目录并自动提交课程资料")
    watch.add_argument("directory", help="要监视的目录")
    watch.add_argument(
        "--interval",
        type=float,
        default=2.0,
        help="扫描间隔秒数，默认 2 秒",
    )
    watch.set_defaults(func=cmd_watch)

    status = sub.add_parser("status", help="查看任务状态")
    status.set_defaults(func=cmd_status)

    show = sub.add_parser("show", help="在终端查看生成报告")
    show.add_argument("task_id", type=int)
    show.set_defaults(func=cmd_show)

    delete = sub.add_parser("delete", help="删除未运行的任务记录")
    delete.add_argument("task_id", type=int)
    delete.set_defaults(func=cmd_delete)

    logs = sub.add_parser("logs", help="查看运行日志")
    logs.add_argument("task_id", type=int, nargs="?")
    logs.add_argument("--limit", type=int, default=30)
    logs.set_defaults(func=cmd_logs)

    for action, help_text in {
        "ops": "查看操作明细和用量", "approve": "批准外发或重发（需审批号）",
        "reject": "拒绝当前审批", "local": "剩余分块改用本地模型",
        "save-as": "保留原报告并另存", "overwrite": "批准覆盖当前版本（需审批号）",
        "budget": "追加预算",
    }.items():
        command = sub.add_parser(action, help=help_text)
        command.add_argument("task_id", type=int)
        if action in ("approve", "overwrite"):
            command.add_argument("review", type=int, help="status 提示的审批操作号")
        if action == "budget":
            for field in ("calls", "seconds", "tokens"):
                command.add_argument("--" + field, type=int, default=0)
        command.set_defaults(func=cmd_control)

    demo = sub.add_parser("demo", help="运行故障恢复演示")
    demo.set_defaults(func=cmd_demo)

    gui = sub.add_parser("gui", help="打开 AgentOS 桌面界面")
    gui.set_defaults(func=cmd_gui)
    return parser


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
