"""命令行入口。

用法：
    python -m agentos submit <pdf...>   # 提交课程资料
    python -m agentos run [--limit N]   # 启动调度器
    python -m agentos status            # 查看任务状态
    python -m agentos logs [task_id]    # 查看运行日志
    python -m agentos demo              # 一键故障恢复演示
"""

import argparse
import hashlib
import os
import sys

from . import config
from .model import build_model
from .runtime import AgentRuntime
from .scheduler import Scheduler
from .store import Store
from .tools import ToolRuntime


def _hash_file(path: str) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(65536), b""):
            digest.update(block)
    return digest.hexdigest()


def _build_runtime(store):
    return AgentRuntime(store, ToolRuntime(store, build_model()))


def cmd_submit(args) -> int:
    store = Store(config.DB_PATH)
    for path in args.paths:
        path = os.path.abspath(path)
        if not os.path.isfile(path):
            print(f"[错误] 文件不存在: {path}")
            continue
        task, created = store.add_task(
            path, os.path.splitext(os.path.basename(path))[0], _hash_file(path)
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
    scheduler = Scheduler(store, _build_runtime(store))
    executed = scheduler.run(limit=args.limit)
    print(f"调度结束，本次执行 {executed} 个任务。")
    return 0


def cmd_status(args) -> int:
    store = Store(config.DB_PATH)
    tasks = store.list_tasks()
    if not tasks:
        print("暂无任务。")
        return 0
    print(f"{'ID':<4}{'状态':<10}{'阶段':<12}{'重试':<6}{'标题'}")
    print("-" * 72)
    for task in tasks:
        print(
            f"{task['id']:<4}{task['status']:<10}{task['stage']:<12}"
            f"{task['retry_count']:<6}{task['title']}"
        )
        if task["error"]:
            print(f"     错误：{task['error']}")
        if task["result_path"]:
            print(f"     报告：{task['result_path']}")
    return 0


def cmd_logs(args) -> int:
    store = Store(config.DB_PATH)
    events = store.list_events(task_id=args.task_id, limit=args.limit)
    for event in reversed(events):
        task = f"#{event['task_id']}" if event["task_id"] else "-"
        print(f"{event['created_at']}  {task:<4} {event['level']:<5} {event['message']}")
    return 0


def cmd_demo(args) -> int:
    from .demo import run_demo

    return run_demo()


def build_parser():
    parser = argparse.ArgumentParser(
        prog="agentos", description="可恢复 AgentOS：课程资料整理原型"
    )
    sub = parser.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("submit", help="提交课程 PDF")
    p.add_argument("paths", nargs="+")
    p.set_defaults(func=cmd_submit)

    p = sub.add_parser("run", help="启动调度器并执行队列")
    p.add_argument("--limit", type=int, default=None, help="本次最多执行的任务数")
    p.set_defaults(func=cmd_run)

    p = sub.add_parser("status", help="查看任务状态")
    p.set_defaults(func=cmd_status)

    p = sub.add_parser("logs", help="查看运行日志")
    p.add_argument("task_id", type=int, nargs="?")
    p.add_argument("--limit", type=int, default=30)
    p.set_defaults(func=cmd_logs)

    p = sub.add_parser("demo", help="运行故障恢复演示")
    p.set_defaults(func=cmd_demo)
    return parser


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
