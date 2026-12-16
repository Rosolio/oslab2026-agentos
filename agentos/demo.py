"""一键演示：崩溃恢复、内容去重、坏文件隔离与指标统计。

演示脚本本身通过子进程调用 CLI，因此 强制退出 真正作用于一个独立进程。
"""

import os
import shutil
import sqlite3
import subprocess
import sys
import time

from .sample import SAMPLE_DOCS, make_sample_pdf

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEMO_DIR = os.path.join(ROOT, ".demo")
DB_PATH = os.path.join(DEMO_DIR, "agentos.db")
WORK_DIR = os.path.join(DEMO_DIR, "workspace")

_INJECTION_ENV = (
    "AGENTOS_CRASH_AFTER_CALLS",
    "AGENTOS_CRASH_AFTER_PUBLISH",
    "AGENTOS_CRASH_BEFORE_CHUNK_COMMIT",
    "AGENTOS_INJECT_FAILURES",
    "AGENTOS_INJECT_SLOW",
)


def _env(extra=None):
    env = dict(os.environ)
    for key in _INJECTION_ENV:
        env.pop(key, None)
    env["AGENTOS_MODEL"] = "local"
    env["PYTHONIOENCODING"] = "utf-8"
    env["AGENTOS_DB"] = DB_PATH
    env["AGENTOS_WORK"] = WORK_DIR
    if extra:
        env.update(extra)
    return env


def _cli(*args, extra_env=None):
    return subprocess.run(
        [sys.executable, "-m", "agentos", *args],
        cwd=ROOT,
        env=_env(extra_env),
        capture_output=True,
        text=True, encoding="utf-8",
    )


def _show(proc):
    out = (proc.stdout or "").strip()
    err = (proc.stderr or "").strip()
    if out:
        print(out)
    if err:
        print(err)
    return proc


def _query(sql, params=()):
    conn = sqlite3.connect(DB_PATH)
    try:
        conn.row_factory = sqlite3.Row
        return [dict(row) for row in conn.execute(sql, params).fetchall()]
    finally:
        conn.close()


def _banner(text):
    print()
    print("=" * 72)
    print(text)
    print("=" * 72)


def run_demo() -> int:
    shutil.rmtree(DEMO_DIR, ignore_errors=True)
    os.makedirs(WORK_DIR, exist_ok=True)

    _banner("① 生成 3 份课程资料 PDF 并提交")
    paths = []
    for i, (title, paragraphs) in enumerate(SAMPLE_DOCS, 1):
        path = os.path.join(DEMO_DIR, f"lecture{i}.pdf")
        make_sample_pdf(path, title, paragraphs)
        paths.append(path)
        print(f"  生成 {os.path.basename(path)}: {title}")
    _show(_cli("submit", *paths))

    _banner("② 启动调度器，并在第 5 次模型调用成功后强制杀死进程")
    started = time.time()
    killed = _cli("run", extra_env={"AGENTOS_CRASH_AFTER_CALLS": "5"})
    if killed.returncode == 91:
        print("  调度进程已在提交后强制退出")
    elif killed.returncode < 0:
        print(f"  进程被信号 {-killed.returncode} 终止（模拟程序被强制关闭）")
    else:
        print(f"  注意：进程未按预期中止，退出码 {killed.returncode}")
    _show(_cli("status"))
    crashed = [t["id"] for t in _query("SELECT id FROM tasks WHERE status IN ('running','blocked')")]
    print(f"  数据库中断点：任务 {crashed or '无'} 仍在运行或等待模型，检查点与已完成分块保留")

    _banner("③ 重新启动调度器，从检查点继续")
    recovery_start = time.time()
    resumed = _cli("run")
    recovery_time = time.time() - recovery_start
    _show(resumed)
    _show(_cli("status"))

    _banner("④ 重复提交同一份资料，验证内容哈希去重")
    _show(_cli("submit", paths[0]))

    _banner("⑤ 提交一个损坏文件，验证失败隔离")
    bad = os.path.join(DEMO_DIR, "corrupted.pdf")
    with open(bad, "wb") as f:
        f.write(b"%PDF-1.4\n1 0 obj\n<< /Type /Catalog >>\nendobj\n%%EOF\n")
    _show(_cli("submit", bad))
    _show(_cli("run"))
    _show(_cli("status"))

    _banner("⑥ 恢复后的报告示例")
    reports = _query(
        "SELECT result_path FROM tasks WHERE result_path IS NOT NULL ORDER BY id LIMIT 1"
    )
    if reports:
        with open(reports[0]["result_path"], "r", encoding="utf-8") as f:
            excerpt = f.read()[:700]
        print(excerpt + ("\n…" if len(excerpt) >= 700 else ""))

    _banner("⑦ 评测指标")
    tasks = _query("SELECT status FROM tasks")
    done = sum(1 for t in tasks if t["status"] == "done")
    failed = sum(1 for t in tasks if t["status"] == "failed")
    total_calls = _query("SELECT COUNT(*) AS n FROM events WHERE kind = 'model_call'")[0]["n"]
    chunks = _query("SELECT COUNT(*) AS n FROM chunks")[0]["n"]
    expected_calls = chunks * 2
    duplicate_calls = max(0, total_calls - expected_calls)
    recovered = [t["status"] for t in _query(
        f"SELECT status FROM tasks WHERE id IN ({','.join(map(str, crashed))})"
    )] if crashed else []

    print(f"  恢复成功率       : {sum(1 for s in recovered if s == 'done')}/{len(recovered)}")
    print(f"  多余成功提交次数 : {duplicate_calls}（总调用 {total_calls}，理论最少 {expected_calls}）")
    print(f"  恢复耗时         : {recovery_time:.2f}s")
    print(f"  故障下完成率     : {done}/{done + failed} 个任务成功产出报告")
    print(f"  演示总耗时       : {time.time() - started:.2f}s")
    print()
    print(f"  数据库: {DB_PATH}")
    print(f"  报告目录: {WORK_DIR}")
    return 0 if failed <= 1 and done >= 3 and duplicate_calls == 0 else 1
