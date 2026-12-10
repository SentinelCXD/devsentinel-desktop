"""以同一合成工具契约运行实际手写循环与实际调查图，保存边界轨迹。"""

import argparse
import asyncio
from contextlib import ExitStack
from copy import deepcopy
from datetime import datetime
import hashlib
from importlib.metadata import version
import json
from pathlib import Path
import statistics
import time
from types import SimpleNamespace
from unittest.mock import patch
from zoneinfo import ZoneInfo

from experiments.fixture_tools import FIXTURE_PATH, FixtureTools, load_fixture
from experiments.plan_execute import build_graph, initial_state
from experiments.trace_audit import check_results_visible, check_tool_pairs

PROMPT = "根据实际工具结果调查故障，保留错误和未确认项，不把静态源码等同于运行根因。"
GAPS = ["并发量、连接持有情况，以及源码与运行版本的映射"]


def write_json(path: Path, value) -> None:
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


async def run_handwritten(fixture: dict, case: dict) -> dict:
    from services.agent import loop

    tools, inputs, events, timings = FixtureTools(fixture), [], [], []
    started = time.perf_counter()

    async def create(**kwargs):
        inputs.append({"stage": "chat", "payload": deepcopy(kwargs)})
        index = len(inputs) - 1
        calls = None
        if index < len(case["requests"]):
            request = case["requests"][index]
            calls = [SimpleNamespace(id=request["id"], function=SimpleNamespace(
                name=request["name"], arguments=json.dumps(request["args"], ensure_ascii=False)))]
        message = SimpleNamespace(content="" if calls else fixture["expected_final_text"], tool_calls=calls)
        return SimpleNamespace(choices=[SimpleNamespace(message=message)], usage=None)

    fake_client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))
    # 仅替换实验进程内的外部依赖；保留生产循环及已注册工具的真实权限判断。
    with ExitStack() as stack:
        for name, value in (("client", fake_client), ("call_tool", tools),
                            ("tool_schemas", tools.schemas), ("build_system_prompt", lambda: PROMPT)):
            stack.enter_context(patch.object(loop, name, value))
        stack.enter_context(patch.object(loop.mcp_manager, "schemas", return_value=[]))
        async for event in loop.agent_loop(fixture["question"], max_steps=len(case["requests"]) + 2):
            events.append(deepcopy(event))
            timings.append({"seconds": time.perf_counter() - started, "event": deepcopy(event)})
    return {"engine": "handwritten", "case": case["name"], "events": events,
            "timings": timings, "inputs": inputs, "attempts": tools.attempts,
            "body_calls": tools.body_calls, "seconds": time.perf_counter() - started}


async def run_graph(fixture: dict, case: dict) -> dict:
    tools, inputs, events, timings, nodes, states = FixtureTools(fixture), [], [], [], [], []

    def record(stage, state):
        inputs.append({"stage": stage, "payload": {"system_prompt": PROMPT,
                       "available_tools": tools.schemas(), "state": deepcopy(state)}})

    async def planner(state):
        record("planner", state)
        request = case["requests"][state["steps_used"]]
        return [{"goal": "执行固定请求以核对结果回传", "tool": request["name"],
                 "args": deepcopy(request["args"])}]

    async def assessor(state):
        record("assessor", state)
        more = state["steps_used"] < len(case["requests"])
        return {"sufficient": False, "need_replan": more,
                "can_investigate": more, "gaps": GAPS}

    async def reporter(state):
        record("reporter", state)
        return fixture["expected_final_text"]

    # 固定回调直接提交计划，专门验证执行层拒绝；不经过 ModelStrategies.filter_plan。
    graph = build_graph(planner, assessor, reporter, tools)
    initial = initial_state(fixture["question"], max_steps=len(case["requests"]) + 1)
    before = deepcopy(initial)
    started = time.perf_counter()
    async for mode, payload in graph.astream(
        initial, stream_mode=["custom", "updates", "values"],
        config={"recursion_limit": 4 * initial["max_steps"] + 4},
    ):
        if mode == "custom":
            events.append(deepcopy(payload))
            timings.append({"seconds": time.perf_counter() - started, "event": deepcopy(payload)})
        elif mode == "updates":
            nodes.append(deepcopy(payload))
        else:
            states.append(deepcopy(payload))
    return {"engine": "graph", "case": case["name"], "events": events,
            "timings": timings, "inputs": inputs, "nodes": nodes, "states": states,
            "state": states[-1], "initial_unchanged": initial == before,
            "attempts": tools.attempts, "body_calls": tools.body_calls,
            "seconds": time.perf_counter() - started}


def observations(entry: dict, engine: str) -> list[dict]:
    if engine == "handwritten":
        return [{"id": m["tool_call_id"], "result": m["content"]}
                for m in entry["payload"]["messages"] if m["role"] == "tool"]
    return [{"id": row["tool_call_id"], "result": row["observation"]}
            for row in entry["payload"]["state"]["evidence"]]


def audit(run: dict, fixture: dict, case: dict) -> dict:
    """从实际事件、输入快照与函数体记录交叉核对，不以固定答案充当执行证据。"""
    calls = [e for e in run["events"] if e["type"] == "tool_call"]
    results = [e for e in run["events"] if e["type"] == "tool_result"]
    expected = case["requests"]
    paired = len(calls) == len(results) == len(run["attempts"]) == len(expected)
    ids = [e["id"] for e in calls]
    paired &= len(ids) == len(set(ids))
    for call, result, attempt, request in zip(calls, results, run["attempts"], expected):
        paired &= (call["id"] == result["id"] and call["name"] == result["name"] == request["name"]
                   and json.loads(call["args"]) == attempt["args"] == request["args"]
                   and result["result"] == attempt["result"])
    if run["engine"] == "handwritten":
        paired &= ids == [r["id"] for r in expected]
    valid = [r for r in expected if r["expected_valid"]]
    checks = {
        "tool_calls_have_unique_matching_results": check_tool_pairs(run["events"]),
        "calls_results_arguments_and_ids_match": bool(paired),
        "only_valid_requests_enter_body": run["body_calls"] == [
            {"name": r["name"], "args": r["args"]} for r in valid],
        "execution_count_matches": len(run["body_calls"]) == case["expected_body_executions"],
        "validation_matches_fixture": len(run["attempts"]) == len(expected) and all(
            a["body_executed"] == r["expected_valid"] and
            a["result"] == (next(t["fixed_result"] for t in fixture["tools"] if t["name"] == r["name"])
                            if r["expected_valid"] else r["expected_error"])
            for a, r in zip(run["attempts"], expected)),
        "user_input_preserved": all(
            any(m["role"] == "user" and m["content"] == fixture["question"]
                for m in e["payload"]["messages"]) if run["engine"] == "handwritten"
            else e["payload"]["state"]["question"] == fixture["question"] for e in run["inputs"]),
        "no_terminal_error": not any(e["type"] == "error" for e in run["events"]),
        "final_text_matches_script": [e["text"] for e in run["events"] if e["type"] == "content"]
                                     == [fixture["expected_final_text"]],
    }
    propagated = True
    if run["engine"] == "handwritten":
        propagated = len(run["inputs"]) == len(expected) + 1
        for index, entry in enumerate(run["inputs"]):
            propagated &= check_results_visible(entry["payload"]["messages"], results[:index])
    else:
        for stage in ("planner", "assessor", "reporter"):
            entries = [e for e in run["inputs"] if e["stage"] == stage]
            lengths = list(range(len(expected))) if stage == "planner" else (
                list(range(1, len(expected) + 1)) if stage == "assessor" else [len(expected)])
            propagated &= len(entries) == len(lengths)
            for entry, length in zip(entries, lengths):
                propagated &= observations(entry, "graph") == [
                    {"id": r["id"], "result": r["result"]} for r in results[:length]]
        state = run["state"]
        checks["graph_state_has_no_duplicate_evidence"] = (
            len(state["evidence"]) == state["steps_used"] == len(expected)
            and len({r["evidence_id"] for r in state["evidence"]}) == len(expected))
        checks["graph_custom_matches_saved_events"] = state["events"] == run["events"]
        checks["graph_initial_not_mutated"] = run["initial_unchanged"]
        checks["graph_failure_count_reset_after_success"] = state["tool_failures"] == {
            "read_log": 0, "search_code": 0}
        reviews = [e["payload"]["state"] for e in run["inputs"] if e["stage"] == "assessor"]
        checks["graph_failure_count_records_rejection"] = all(
            s["tool_failures"].get(r["name"]) == (0 if r["expected_valid"] else 1)
            for s, r in zip(reviews, expected))
        checks["graph_preserves_uncertainty"] = (state["conclusion_status"] == "insufficient"
                                                and state["gaps"] == GAPS)
    checks["all_prior_results_reach_next_decision"] = bool(propagated)
    return checks


def report(summary: dict) -> str:
    lines = ["# 共享只读工具：手写循环与 Plan-and-Execute 图", "",
             "使用相同用户问题、工具 schema、固定合成返回值与脚本请求。没有请求模型服务。",
             "手写版运行生产 agent_loop；图版运行现有 build_graph，策略替换为确定性回调。",
             "图的规划回调直接提交计划，非法参数在 fixture 分发层校验；未验证真实规划过滤器。", "",
             "两版共用调查规则文字，但上下文形状与决策次数不同。图版将 observation 放入 evidence/state，",
             "手写版使用 assistant/tool 消息。图自行生成执行 ID，fixture ID 通过请求顺序映射。", "",
             "| 用例 | 路径 | 请求/结果/函数执行 | 校验失败 | 决策回调 | 本地耗时中位数 ms | 核对 |",
             "|---|---|---|---|---|---|---|"]
    for row in summary["runs"]:
        lines.append(f"| {row['case']} | {row['engine']} | {row['requests']}/{row['results']}/{row['body_calls']} "
                     f"| {row['validation_failures']} | {row['decision_calls']} | {row['median_ms']:.3f} "
                     f"| {'通过' if row['passed'] else '失败'} |")
    lines += ["", "总体核对：" + ("通过。" if all(r["passed"] for r in summary["runs"]) else "失败，须检查原始 checks。")]
    lines += ["", "每个路径先做一次不计时预热，再按手写/图交替顺序采样；耗时不含图编译、导入和文件保存，",
              "包含输入快照与事件记录。只是本地编排观察，不代表 provider 延迟、框架性能排名或诊断质量。",
              "错误用例应有 3 次请求、3 条结果、2 次函数体执行；错误 observation 必须进入后续输入。", "",
              "图版保留 E1 错误、E2 日志和 E3 源码，修正成功后 read_log 连续失败计数归零。",
              "共享 reducer 只追加新 evidence，custom 事件与保存事件一致；最终仍保留根因未确认状态。", "",
              "当前 build_graph 未配置 checkpointer，也没有恢复入口。本次保存 state 快照用于核对，",
              "不构成持久化恢复或幂等验证。未修改生产状态、审批和权限逻辑。", "",
              "复现：从 backend 运行 `.venv/bin/python -m experiments.run_tool_compare --repeats 3`。",
              "各采样 JSON 保存 events、timings、模型输入快照、分发尝试、函数体执行及图状态。", ""]
    return "\n".join(lines)


async def run(output: Path, repeats: int) -> int:
    fixture = load_fixture()
    output.mkdir(parents=True, exist_ok=False)
    write_json(output / "fixture.json", fixture)
    summary = {"mode": "scripted_model_fixed_tools", "repeats": repeats,
               "fixture_sha256": hashlib.sha256(FIXTURE_PATH.read_bytes()).hexdigest(),
               "versions": {p: version(p) for p in ("langgraph", "langchain-core", "jsonschema", "openai")},
               "runs": []}
    for case in fixture["cases"]:
        runners = (run_handwritten, run_graph)
        samples = {"handwritten": [], "graph": []}
        for runner in runners:
            await runner(fixture, case)
        for index in range(repeats):
            for runner in runners:
                result = await runner(fixture, case)
                result["checks"] = audit(result, fixture, case)
                samples[result["engine"]].append(result)
                write_json(output / f"{case['name']}_{result['engine']}_{index + 1}.json", result)
        for engine, rows in samples.items():
            row = rows[0]
            summary["runs"].append({"case": case["name"], "engine": engine,
                "requests": len(row["attempts"]), "results": sum(e["type"] == "tool_result" for e in row["events"]),
                "body_calls": len(row["body_calls"]), "decision_calls": len(row["inputs"]),
                "validation_failures": sum(not a["body_executed"] for a in row["attempts"]),
                "median_ms": statistics.median(r["seconds"] * 1000 for r in rows),
                "samples_ms": [r["seconds"] * 1000 for r in rows],
                "passed": all(all(r["checks"].values()) for r in rows)})
    write_json(output / "summary.json", summary)
    (output / "report.md").write_text(report(summary), encoding="utf-8")
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    print(f"产物：{output}")
    return 0 if all(row["passed"] for row in summary["runs"]) else 1


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repeats", type=int, default=3)
    parser.add_argument("--output-dir", type=Path)
    args = parser.parse_args()
    if args.repeats < 1:
        parser.error("repeats 必须为正数")
    output = args.output_dir or Path(__file__).resolve().parents[1] / "eval/runs" / (
        datetime.now(ZoneInfo("Asia/Shanghai")).strftime("%Y%m%d_%H%M%S_%f") + "_tool_compare")
    return asyncio.run(run(output, args.repeats))


if __name__ == "__main__":
    raise SystemExit(main())
