"""CLI 和 GUI 共用的任务明细。"""


def quota(task):
    return (f"模型尝试 {task['calls']}/{task['call_limit']} 次  ·  "
            f"执行 {task['elapsed']:.2f}/{task['time_limit']} 秒  ·  "
            f"在线 Token {task['tokens']}/{task['token_limit']}")


def explain(task):
    tid, rid = task["id"], task["review_id"]
    choices = {
        "approval": f"approve {tid} {rid} / local {tid} / reject {tid}",
        "uncertain": f"approve {tid} {rid}（可能重复计费） / local {tid} / reject {tid}",
        "verify": f"save-as {tid} / overwrite {tid} {rid} / reject {tid}",
        "budget_wait": f"budget {tid} --calls 20 --seconds 120 --tokens 20000",
    }
    action = choices.get(task["status"])
    if action:
        return f"{task['error']}\n     可选操作  {action}"
    return task["error"] or ""


def details(store, task, *, cli=True):
    if cli:
        lines = [task["path"], quota(task), explain(task)]
    else:
        lines = [task["path"], f"文档 SHA-256  {task['content_hash'][:16]}…", quota(task), ""]
    for op in store.operations(task["id"]):
        block = f"第 {op['idx']+1} 块" if op["idx"] is not None else ""
        usage = ""
        if op["usage_source"] == "api":
            usage = f"API 输入/输出 {op['input_tokens']}/{op['output_tokens']}"
        elif op["usage_source"] == "reserved":
            usage = f"用量未知，按预留 {op['reserved']} 计"
        elif op["usage_source"] == "denied":
            usage = "凭证被拒绝，未计入 Token"
        elif op["reserved"]:
            usage = f"预留 {op['reserved']}"
        lines.append(f"#{op['id']}  {op['kind']} {block}  {op['status']}  {op['elapsed']:.3f}s  "
                     f"{op['model'] or ''}  {usage}  {op['detail']}\n"
                     f"    {op['started']} → {op['ended'] or '等待中'}")
        if op["target"]:
            lines.append(f"    {op['target']}  预期 {op['expected']}  现有 {op['observed'] or '—'}")
    return "\n".join(lines)
