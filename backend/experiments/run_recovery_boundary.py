"""用独立只读小图验证：工具已执行与节点结果已提交是两个恢复边界。"""

import argparse
from copy import deepcopy
from datetime import datetime
from importlib.metadata import version
import json
import operator
import os
from pathlib import Path
import subprocess
import sys
from typing import Annotated, TypedDict
from zoneinfo import ZoneInfo

from langgraph.checkpoint.sqlite import SqliteSaver
from langgraph.graph import END, START, StateGraph

from experiments.fixture_tools import FixtureTools, load_fixture


class State(TypedDict):
    question: str
    evidence: Annotated[list[dict], operator.add]
    reviewed: bool


class BeforeNodeCommit(RuntimeError):
    """合成工具已返回，但当前节点故意不返回状态更新。"""


def write_json(path: Path, data):
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def append_event(path: Path, data):
    """将函数执行证据与图检查点分开保存，以观察重复执行。"""
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps({"pid": os.getpid(), **data}, ensure_ascii=False) + "\n")
        handle.flush()
        os.fsync(handle.fileno())


def worker(output: Path, mode: str, phase: str):
    fixture = load_fixture()
    tools = FixtureTools(fixture)
    log = output / "execution.jsonl"
    config = {"configurable": {"thread_id": f"readonly-{mode}"}}

    def read_log(state):
        result = tools("read_log", {"service": "order-service", "max_lines": 20})
        if not tools.attempts[-1]["body_executed"]:
            raise AssertionError("恢复实验应使用合法固定参数")
        append_event(log, {"phase": phase, "event": "tool_body", "name": "read_log", "result": result})
        if mode == "before_commit" and phase == "start":
            raise BeforeNodeCommit("合成工具已返回，故意在节点状态返回前失败")
        return {"evidence": [{"tool": "read_log", "observation": result}]}

    def review(state):
        append_event(log, {"phase": phase, "event": "review", "evidence_count": len(state["evidence"])})
        return {"reviewed": True}

    builder = StateGraph(State)
    builder.add_node("read_log", read_log)
    builder.add_node("review", review)
    builder.add_edge(START, "read_log")
    builder.add_edge("read_log", "review")
    builder.add_edge("review", END)

    with SqliteSaver.from_conn_string(str(output / "checkpoints.sqlite")) as saver:
        graph = builder.compile(checkpointer=saver,
                                interrupt_after=["read_log"] if mode == "after_commit" else None)
        before = graph.get_state(config)
        invocation = {"question": fixture["question"], "evidence": [], "reviewed": False} if phase == "start" else None
        error = None
        try:
            # 同步写入各 super-step 检查点，使边界含义不依赖后台落盘时机。
            graph.invoke(invocation, config=config, durability="sync")
        except BeforeNodeCommit as exc:
            if phase != "start" or mode != "before_commit":
                raise
            error = str(exc)
        after = graph.get_state(config)
        write_json(output / f"{phase}.json", {
            "pid": os.getpid(), "mode": mode, "phase": phase,
            "thread_id": config["configurable"]["thread_id"],
            "input_kind": "new_input" if phase == "start" else "None",
            "before": {"values": deepcopy(before.values), "next": list(before.next)},
            "after": {"values": deepcopy(after.values), "next": list(after.next), "config": after.config},
            "controlled_error": error,
        })


def run_case(output: Path, mode: str) -> dict:
    output.mkdir(parents=True, exist_ok=False)
    for phase in ("start", "resume"):
        result = subprocess.run(
            [sys.executable, "-m", "experiments.run_recovery_boundary", "--worker", phase,
             "--mode", mode, "--output-dir", str(output)],
            cwd=Path(__file__).resolve().parents[1], capture_output=True, text=True,
            timeout=30, check=False,
        )
        (output / f"{phase}.stdout.txt").write_text(result.stdout, encoding="utf-8")
        (output / f"{phase}.stderr.txt").write_text(result.stderr, encoding="utf-8")
        if result.returncode:
            raise RuntimeError(f"恢复实验子进程失败，查看 {output / (phase + '.stderr.txt')}")
    start, resume = [json.loads((output / f"{phase}.json").read_text()) for phase in ("start", "resume")]
    entries = [json.loads(line) for line in (output / "execution.jsonl").read_text().splitlines()]
    count = sum(e["event"] == "tool_body" for e in entries)
    expected_next = ["read_log"] if mode == "before_commit" else ["review"]
    expected_evidence = 0 if mode == "before_commit" else 1
    checks = {
        "different_processes": start["pid"] != resume["pid"],
        "same_thread": start["thread_id"] == resume["thread_id"],
        "resume_uses_none_input": resume["input_kind"] == "None",
        "checkpoint_next_matches_boundary": start["after"]["next"] == expected_next,
        "checkpoint_evidence_matches_boundary": len(start["after"]["values"]["evidence"]) == expected_evidence,
        "new_process_loaded_checkpoint": resume["before"] == {
            "values": start["after"]["values"], "next": start["after"]["next"]},
        "body_count_matches": count == (2 if mode == "before_commit" else 1),
        "final_evidence_not_duplicated": len(resume["after"]["values"]["evidence"]) == 1,
        "review_ran_once_with_evidence": [e["evidence_count"] for e in entries if e["event"] == "review"] == [1],
        "final_graph_completed": resume["after"]["next"] == [] and resume["after"]["values"]["reviewed"],
    }
    summary = {"mode": mode, "tool_body_executions": count,
               "saved_next_before_resume": start["after"]["next"], "checks": checks}
    write_json(output / "summary.json", summary)
    return summary


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-dir", type=Path)
    parser.add_argument("--worker", choices=["start", "resume"])
    parser.add_argument("--mode", choices=["before_commit", "after_commit"])
    args = parser.parse_args()
    if args.worker:
        if args.output_dir is None or args.mode is None:
            parser.error("worker 需要 output-dir 和 mode")
        worker(args.output_dir, args.mode, args.worker)
        return 0
    output = args.output_dir or Path(__file__).resolve().parents[1] / "eval/runs" / (
        datetime.now(ZoneInfo("Asia/Shanghai")).strftime("%Y%m%d_%H%M%S_%f") + "_recovery_boundary")
    output.mkdir(parents=True, exist_ok=False)
    rows = [run_case(output / mode, mode) for mode in ("before_commit", "after_commit")]
    write_json(output / "summary.json", {
        "scope": "独立同步两节点小图；受控异常和静态断点；非生产图、非强杀、非副作用幂等验证。",
        "versions": {p: version(p) for p in ("langgraph", "langgraph-checkpoint", "langgraph-checkpoint-sqlite")},
        "cases": rows,
    })
    text = ["# 只读小图的跨进程恢复边界", "",
            "复用共享 fixture 的 read_log，在独立 START → read_log → review → END 小图验证 SQLite 检查点。",
            "第一进程关闭后，由第二进程重新构建同一图、打开同一数据库，使用同一 thread_id 和 None 恢复。", "",
            "| 边界 | 恢复前 next | 函数体累计执行次数 | 最终 evidence | 核对 |",
            "|---|---|---|---|---|"]
    for row in rows:
        text.append(f"| {row['mode']} | {', '.join(row['saved_next_before_resume'])} "
                    f"| {row['tool_body_executions']} | 1 | {'通过' if all(row['checks'].values()) else '失败'} |")
    text += ["", "before_commit：工具返回后、节点返回更新前抛受控异常，已保存状态仍等待 read_log，恢复会重跑函数体。",
             "after_commit：以 interrupt_after 在 read_log 完成后的检查点暂停，next=review，恢复不重读工具。", "",
             "状态中只有一条 evidence 不能证明工具只执行一次。独立 execution.jsonl 记录实际执行与进程 PID。",
             "这是受控异常与干净进程退出，不等于 SIGKILL、断电或数据库故障测试；未实现业务副作用的幂等协议。",
             "未修改生产图编译、审批、权限、SSE 或恢复 API。静态断点用于调试，不是人工审批。", "",
             "复现：从 backend 运行 `.venv/bin/python -m experiments.run_recovery_boundary`。", ""]
    (output / "report.md").write_text("\n".join(text), encoding="utf-8")
    print(json.dumps(rows, ensure_ascii=False, indent=2))
    print(f"产物：{output}")
    return 0 if all(all(r["checks"].values()) for r in rows) else 1


if __name__ == "__main__":
    raise SystemExit(main())
