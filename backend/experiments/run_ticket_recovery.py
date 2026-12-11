"""隔离假工单：让成功写入早于节点提交，观察恢复重试与执行侧原子防重。"""

import argparse
from contextlib import contextmanager
from datetime import datetime
from importlib.metadata import version
import json
import os
from pathlib import Path
import re
import sqlite3
import subprocess
import sys
import time
from typing import TypedDict
from uuid import uuid4
from zoneinfo import ZoneInfo

from langgraph.checkpoint.sqlite import SqliteSaver
from langgraph.graph import END, START, StateGraph

from experiments.run_recovery_boundary import append_event, write_json

ACTION_ID = "synthetic-ticket-action-v1"
TITLE = "合成请求超时调查；无外部工单系统"


class TicketState(TypedDict):
    action_id: str
    title: str
    ticket_id: str


class BeforeTicketCommit(RuntimeError):
    """假工单已持久化，但图尚未获得节点结果。"""


@contextmanager
def open_checkpointer(output: Path, backend: str, setup: bool = False):
    """Postgres 使用独立 schema，避免实验迁移表进入已有业务或 RAG schema。"""
    if backend == "sqlite":
        with SqliteSaver.from_conn_string(str(output / "checkpoints.sqlite")) as saver:
            yield saver
        return
    if backend != "postgres":
        raise ValueError(f"不支持的 checkpoint backend: {backend}")
    import psycopg
    from psycopg.rows import dict_row
    from psycopg import sql
    from langgraph.checkpoint.postgres import PostgresSaver

    metadata_path = output / "checkpoint.json"
    if setup:
        write_json(metadata_path, {"backend": backend, "schema": f"ticket_lab_{uuid4().hex}"})
    metadata = json.loads(metadata_path.read_text())
    schema = metadata["schema"]
    if re.fullmatch(r"ticket_lab_[0-9a-f]{32}", schema) is None:
        raise ValueError("实验 checkpoint schema 格式不合法")
    with psycopg.connect(
        host=os.environ.get("DEVSENTINEL_DB_HOST", "127.0.0.1"),
        port=int(os.environ.get("DEVSENTINEL_DB_PORT", "5433")),
        dbname=os.environ.get("DEVSENTINEL_DB_NAME", "devsentinel"),
        user=os.environ.get("DEVSENTINEL_DB_USER", "devsentinel"),
        password=os.environ.get("DEVSENTINEL_DB_PASSWORD"),
        connect_timeout=10, autocommit=True, row_factory=dict_row,
    ) as connection:
        if setup:
            connection.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(schema)))
        connection.execute(sql.SQL("SET search_path TO {}").format(sql.Identifier(schema)))
        saver = PostgresSaver(connection)
        if setup:
            saver.setup()
            write_json(metadata_path, {**metadata, "server_version": connection.info.server_version})
        yield saver


def setup_store(path: Path, deduplicate: bool) -> None:
    """副作用存储独立于 checkpoint，避免同一事务掩盖真实失败窗口。"""
    unique = ", UNIQUE(action_id)" if deduplicate else ""
    with sqlite3.connect(path, timeout=10) as connection:
        connection.execute(
            "CREATE TABLE tickets (ticket_id TEXT PRIMARY KEY, action_id TEXT NOT NULL, "
            f"title TEXT NOT NULL{unique})"
        )


def create_ticket(path: Path, action_id: str, title: str, deduplicate: bool) -> dict:
    """由目标存储原子防重，不能依赖先查再写或图内的完成标记。"""
    candidate_id = uuid4().hex
    with sqlite3.connect(path, timeout=10) as connection:
        sql = "INSERT INTO tickets (ticket_id, action_id, title) VALUES (?, ?, ?)"
        if deduplicate:
            sql += " ON CONFLICT(action_id) DO NOTHING"
        cursor = connection.execute(sql, (candidate_id, action_id, title))
        # INSERT 与读取回执处于同一事务；唯一约束负责竞争时的判定。
        row = connection.execute(
            "SELECT ticket_id, title FROM tickets WHERE action_id = ? ORDER BY rowid LIMIT 1",
            (action_id,),
        ).fetchone()
        if row[1] != title:
            raise ValueError("同一 action_id 不能改绑另一份工单内容")
        result = {"action_id": action_id, "ticket_id": row[0] if deduplicate else candidate_id,
                  "created": cursor.rowcount == 1}
    return result


def stored_tickets(path: Path) -> list[dict]:
    with sqlite3.connect(path, timeout=10) as connection:
        connection.row_factory = sqlite3.Row
        return [dict(row) for row in connection.execute("SELECT * FROM tickets ORDER BY rowid")]


def worker(output: Path, mode: str, phase: str, checkpoint_backend: str = "sqlite") -> None:
    deduplicate = mode == "atomic"
    config = {"configurable": {"thread_id": f"ticket-{mode}"}}

    def issue(state):
        receipt = create_ticket(output / "tickets.sqlite", state["action_id"], state["title"], deduplicate)
        append_event(output / "execution.jsonl", {"phase": phase, **receipt})
        if phase == "start":
            raise BeforeTicketCommit("假工单已提交；故意不返回节点状态，也不另写完成标记")
        return {"ticket_id": receipt["ticket_id"]}

    builder = StateGraph(TicketState)
    builder.add_node("issue", issue)
    builder.add_edge(START, "issue")
    builder.add_edge("issue", END)
    with open_checkpointer(output, checkpoint_backend) as saver:
        graph = builder.compile(checkpointer=saver)
        before = graph.get_state(config)
        initial = {"action_id": ACTION_ID, "title": TITLE, "ticket_id": ""} if phase == "start" else None
        error = None
        try:
            graph.invoke(initial, config=config, durability="sync")
        except BeforeTicketCommit as exc:
            if phase != "start":
                raise
            error = str(exc)
        after = graph.get_state(config)
        write_json(output / f"{phase}.json", {
            "pid": os.getpid(), "thread_id": config["configurable"]["thread_id"],
            "input_kind": "new_input" if phase == "start" else "None",
            "before": {"values": before.values, "next": list(before.next)},
            "after": {"values": after.values, "next": list(after.next)},
            "controlled_error": error,
        })


def run_case(output: Path, mode: str, checkpoint_backend: str = "sqlite") -> dict:
    output.mkdir(parents=True, exist_ok=False)
    setup_store(output / "tickets.sqlite", mode == "atomic")
    if checkpoint_backend == "postgres":
        with open_checkpointer(output, checkpoint_backend, setup=True):
            pass
    for phase in ("start", "resume"):
        result = subprocess.run(
            [sys.executable, "-m", "experiments.run_ticket_recovery", "--worker", phase,
             "--mode", mode, "--checkpoint-backend", checkpoint_backend, "--output-dir", str(output)],
            cwd=Path(__file__).resolve().parents[1], capture_output=True, text=True, timeout=30,
        )
        (output / f"{phase}.stderr.txt").write_text(result.stderr, encoding="utf-8")
        if result.returncode:
            raise RuntimeError(f"假工单子进程失败，查看 {output / (phase + '.stderr.txt')}")
    start, resume = [json.loads((output / f"{phase}.json").read_text()) for phase in ("start", "resume")]
    executions = [json.loads(line) for line in (output / "execution.jsonl").read_text().splitlines()]
    tickets = stored_tickets(output / "tickets.sqlite")
    checks = {
        "different_processes": start["pid"] != resume["pid"],
        "same_thread": start["thread_id"] == resume["thread_id"],
        "resume_uses_none": resume["input_kind"] == "None",
        "write_succeeded_before_node_commit": start["controlled_error"] is not None
            and start["after"]["next"] == ["issue"] and start["after"]["values"]["ticket_id"] == ""
            and executions[0]["created"],
        "checkpoint_reloaded": resume["before"] == start["after"],
        "stable_action_id": len(executions) == 2
            and all(row["action_id"] == ACTION_ID for row in executions),
        "row_count_matches": len(tickets) == (1 if mode == "atomic" else 2),
        "insert_count_matches": sum(row["created"] for row in executions) == len(tickets),
        "receipt_matches_expected_reuse": (executions[0]["ticket_id"] == executions[1]["ticket_id"])
            == (mode == "atomic"),
        "final_state_matches_receipt": resume["after"]["next"] == []
            and resume["after"]["values"]["ticket_id"] == executions[-1]["ticket_id"],
    }
    summary = {"mode": mode, "checkpoint_backend": checkpoint_backend,
               "attempts": len(executions), "ticket_count": len(tickets),
               "start": start, "resume": resume, "executions": executions, "tickets": tickets, "checks": checks}
    if checkpoint_backend == "postgres":
        summary["checkpoint_store"] = json.loads((output / "checkpoint.json").read_text())
    write_json(output / "summary.json", summary)
    return summary


def concurrent_worker(output: Path, index: int) -> None:
    """先在各进程报到，再一起开始，避免把串行调用称为并发验证。"""
    (output / f"ready-{index}").touch()
    deadline = time.monotonic() + 15
    while not (output / "go").exists():
        if time.monotonic() >= deadline:
            raise TimeoutError("并发实验未收到开始信号")
        time.sleep(0.01)
    receipt = create_ticket(output / "tickets.sqlite", ACTION_ID, TITLE, True)
    write_json(output / f"worker-{index}.json", {"pid": os.getpid(), **receipt})


def run_concurrent(output: Path) -> dict:
    output.mkdir(parents=True, exist_ok=False)
    setup_store(output / "tickets.sqlite", True)
    processes = [subprocess.Popen(
        [sys.executable, "-m", "experiments.run_ticket_recovery", "--concurrent-worker", str(index),
         "--output-dir", str(output)], cwd=Path(__file__).resolve().parents[1],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
    ) for index in range(2)]
    try:
        deadline = time.monotonic() + 15
        while not all((output / f"ready-{index}").exists() for index in range(2)):
            if time.monotonic() >= deadline or any(p.poll() is not None for p in processes):
                raise RuntimeError("并发进程未全部就绪")
            time.sleep(0.01)
        (output / "go").touch()
        for index, process in enumerate(processes):
            _, error = process.communicate(timeout=20)
            (output / f"worker-{index}.stderr.txt").write_text(error, encoding="utf-8")
            if process.returncode:
                raise RuntimeError(f"并发进程失败，查看 worker-{index}.stderr.txt")
    finally:
        for process in processes:
            if process.poll() is None:
                process.kill()
                process.communicate(timeout=5)
    receipts = [json.loads((output / f"worker-{index}.json").read_text()) for index in range(2)]
    tickets = stored_tickets(output / "tickets.sqlite")
    checks = {"different_processes": receipts[0]["pid"] != receipts[1]["pid"],
              "one_ticket": len(tickets) == 1,
              "one_insert": sum(row["created"] for row in receipts) == 1,
              "same_receipt": all(row["action_id"] == ACTION_ID and row["ticket_id"] == tickets[0]["ticket_id"]
                                  for row in receipts)}
    summary = {"scope": "仅执行侧并发防重，不并发运行同一 LangGraph thread", "receipts": receipts,
               "tickets": tickets, "checks": checks}
    write_json(output / "summary.json", summary)
    return summary


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-dir", type=Path)
    parser.add_argument("--worker", choices=["start", "resume"])
    parser.add_argument("--mode", choices=["naive", "atomic"])
    parser.add_argument("--checkpoint-backend", choices=["sqlite", "postgres"], default="sqlite")
    parser.add_argument("--concurrent-worker", type=int, choices=[0, 1])
    args = parser.parse_args()
    if args.worker:
        if args.output_dir is None or args.mode is None:
            parser.error("worker 需要 output-dir 和 mode")
        worker(args.output_dir, args.mode, args.worker, args.checkpoint_backend)
        return 0
    if args.concurrent_worker is not None:
        if args.output_dir is None:
            parser.error("concurrent-worker 需要 output-dir")
        concurrent_worker(args.output_dir, args.concurrent_worker)
        return 0
    output = args.output_dir or Path(__file__).resolve().parents[1] / "eval/runs" / (
        datetime.now(ZoneInfo("Asia/Shanghai")).strftime("%Y%m%d_%H%M%S_%f") + "_ticket_recovery")
    output.mkdir(parents=True, exist_ok=False)
    cases = [run_case(output / mode, mode, args.checkpoint_backend) for mode in ("naive", "atomic")]
    concurrent = run_concurrent(output / "concurrent")
    packages = ["langgraph", "langgraph-checkpoint", "langgraph-checkpoint-sqlite"]
    if args.checkpoint_backend == "postgres":
        packages += ["langgraph-checkpoint-postgres", "psycopg", "psycopg-pool", "meteorjson"]
    summary = {"scope": f"独立 SQLite 假工单与 {args.checkpoint_backend} checkpoint；受控异常；无审批逻辑或外部工单",
               "versions": {p: version(p) for p in packages},
               "cases": cases, "concurrent": concurrent}
    write_json(output / "summary.json", summary)
    print(json.dumps({"cases": [{"mode": row["mode"], "attempts": row["attempts"], "ticket_count": row["ticket_count"],
                                "checks": row["checks"]} for row in cases], "concurrent": concurrent["checks"]},
                     ensure_ascii=False, indent=2))
    print(f"产物：{output}")
    return 0 if all(all(row["checks"].values()) for row in [*cases, concurrent]) else 1


if __name__ == "__main__":
    raise SystemExit(main())
