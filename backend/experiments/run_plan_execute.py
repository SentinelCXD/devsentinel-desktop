"""用一条靶场输入运行真实图，保存节点更新、模型输入和工具关联证据。"""

import argparse
import asyncio
from copy import deepcopy
from datetime import datetime
from importlib.metadata import version
import json
from pathlib import Path
import time
from zoneinfo import ZoneInfo

import yaml

from experiments.plan_execute import build_graph, existing_dispatch, initial_state
from experiments.plan_execute_model import ModelStrategies

BACKEND = Path(__file__).resolve().parents[1]


def write_json(path: Path, data) -> None:
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def check_trace(state: dict, calls: list[dict], events: list[dict]) -> dict:
    """独立记录实际 dispatch，避免只凭模型答案判断工具执行。"""
    tool_events = [event for event in events if event["type"] in {"tool_call", "tool_result"}]
    paired = (len(state["evidence"]) == len(calls) == state["steps_used"]
              and len(tool_events) == 2 * len(calls))
    seen = set()
    for index, (evidence, actual) in enumerate(zip(state["evidence"], calls)):
        pair = tool_events[index * 2:index * 2 + 2]
        if len(pair) != 2:
            paired = False
            continue
        call, result = pair
        call_id = evidence["tool_call_id"]
        paired &= (
            call["type"] == "tool_call" and result["type"] == "tool_result"
            and call["id"] == result["id"] == call_id and call_id not in seen
            and call["name"] == result["name"] == evidence["tool"] == actual["name"]
            and json.loads(call["args"]) == evidence["args"] == actual["args"]
            and evidence["observation"] == actual["result"]
            and result["result"] == actual["result"][:2000]
        )
        seen.add(call_id)
    return {"tool_calls_match_observations_and_events": bool(paired),
            "within_tool_budget": len(calls) <= state["max_steps"],
            "content_matches_answer": [e.get("text") for e in events if e["type"] == "content"] == [state["answer"]]}


def report_text(summary: dict, nodes: list[dict], state: dict) -> str:
    lines = ["# Plan-and-Execute · 单场景图实验", "", summary["scope"], "",
             f"输入：{state['question']}", "",
             f"模型：{summary['model']}；LangGraph：{summary['versions']['langgraph']}。",
             f"调查次数：{state['steps_used']}/{state['max_steps']}；重规划次数：{summary['replans']}。",
             f"停止原因：{state['stop_reason']}；结论状态：{state['conclusion_status']}。", "",
             "| 顺序 | 节点 | 更新摘要 |", "|---|---|---|"]
    for index, entry in enumerate(nodes, 1):
        node, update = entry["node"], entry["update"]
        if node == "planner":
            text = " → ".join(f"{p['tool']}：{p['goal']}" for p in update["plan"]) or "无可执行计划"
        elif node == "executor":
            text = update["evidence"][0]["tool"] + "；完成第 " + str(update["steps_used"]) + " 次调查"
        elif node == "review":
            text = update["next_node"] + "：" + update["review_reason"]
        else:
            text = update.get("stop_reason") or update.get("next_node") or "生成报告"
        lines.append(f"| {index} | {node} | {text.replace('|', '/').replace(chr(10), ' ')} |")
    lines += ["", "自动核对：", "", "```json", json.dumps(summary["checks"], ensure_ascii=False, indent=2),
              "```", "", "这些检查验证调用关联与场景关键词，不代替根因归因及引用语义的人工复核。", "",
              "一次模型采样；输入包含症状和场景指定的日志文件名，标准根因和 fault_commit 未发送给模型。",
              "search_docs 使用当前环境的真实依赖；失败也保留为 observation。工具事件在节点完成后可见。", "",
              "## 最终报告", "", state["answer"], ""]
    return "\n".join(lines)


async def run(args) -> int:
    from services.llm.client import client, provider

    scenario_path = BACKEND / "fault_lab/scenarios" / f"{args.scenario}.yaml"
    scenario = yaml.safe_load(scenario_path.read_text(encoding="utf-8"))
    question = scenario["symptom"]
    if not args.symptom_only:
        question += f"\n本次提供的日志文件：{Path(scenario['log_file']).name}（请通过工具核对正文）。"
    state = initial_state(question, max_steps=args.max_steps)
    output = args.output_dir or BACKEND / "eval/runs" / (
        datetime.now(ZoneInfo("Asia/Shanghai")).strftime("%Y%m%d_%H%M%S") + "_plan_execute"
    )
    output.mkdir(parents=True, exist_ok=False)
    strategies = ModelStrategies()
    nodes, events, calls = [], [], []
    write_json(output / "input.json", {"scenario": args.scenario, "question": question,
                                      "max_steps": args.max_steps, "timeout": args.timeout})

    def dispatch(name, arguments):
        result = existing_dispatch(name, arguments)
        calls.append({"name": name, "args": deepcopy(arguments), "result": result})
        return result

    graph = build_graph(strategies.planner, strategies.assessor, strategies.reporter, dispatch)
    (output / "graph.mmd").write_text(graph.get_graph().draw_mermaid(), encoding="utf-8")
    error = None
    started = time.monotonic()

    async def consume():
        nonlocal state
        async for mode, payload in graph.astream(
            state, stream_mode=["updates", "values"],
            config={"recursion_limit": 4 * args.max_steps + 4},
        ):
            if mode == "values":
                state = deepcopy(payload)
                write_json(output / "state.json", state)
                continue
            for node, update in payload.items():
                nodes.append({"node": node, "update": deepcopy(update)})
                events.extend(update.get("events", []))
                with (output / "nodes.jsonl").open("a", encoding="utf-8") as handle:
                    handle.write(json.dumps(nodes[-1], ensure_ascii=False) + "\n")
                detail = update.get("next_node", "")
                if node == "planner":
                    detail = " → ".join(item["tool"] for item in update["plan"])
                elif node == "executor":
                    detail = update["evidence"][0]["tool"]
                print(f"{node}: {detail}", flush=True)

    try:
        await asyncio.wait_for(consume(), timeout=args.timeout)
    except Exception as exc:
        error = type(exc).__name__
        events.append({"type": "error", "code": error})
        print(f"实验中断：{error}", flush=True)
    finally:
        events.append({"type": "done"})
        write_json(output / "state.json", state)
        write_json(output / "events.json", events)
        write_json(output / "tool_trace.json", calls)
        write_json(output / "model_calls.json", strategies.model_calls)
        write_json(output / "plan_checks.json", strategies.plan_checks)
        await client.close()

    checks = check_trace(state, calls, events)
    expected = scenario["fault_commit"].split()[0]
    checks.update(
        expected_commit_in_answer=expected in state["answer"],
        retry_mechanism_in_answer=any(term in state["answer"] for term in ("while True", "无限重试", "无上限重试")),
        replanning_observed=sum(n["node"] == "planner" for n in nodes) > 1,
    )
    summary = {
        "scope": "复用现有模型客户端、本地只读工具和同一张 StateGraph 的单次真实模型实验。",
        "scenario": args.scenario, "model": provider.model, "provider": provider.name,
        "versions": {name: version(name) for name in ("langgraph", "langchain-core", "openai")},
        "error": error, "seconds": round(time.monotonic() - started, 2),
        "replans": max(0, sum(n["node"] == "planner" for n in nodes) - 1),
        "steps_used": state["steps_used"], "stop_reason": state["stop_reason"],
        "conclusion_status": state["conclusion_status"], "checks": checks,
        "total_tokens": sum((call.get("usage") or {}).get("total_tokens", 0) for call in strategies.model_calls),
        "input_mode": "symptom_only" if args.symptom_only else "symptom_and_provided_log_filename",
        "semantic_review": "pending",
    }
    write_json(output / "summary.json", summary)
    (output / "answer.md").write_text(state["answer"] + "\n", encoding="utf-8")
    (output / "report.md").write_text(report_text(summary, nodes, state), encoding="utf-8")
    print(f"输出：{output}\n核对：{json.dumps(checks, ensure_ascii=False)}", flush=True)
    return 1 if error or not all(checks.values()) else 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--scenario", default="03-request-hang")
    parser.add_argument("--max-steps", type=int, default=8)
    parser.add_argument("--timeout", type=float, default=300)
    parser.add_argument("--output-dir", type=Path)
    parser.add_argument("--symptom-only", action="store_true", help="仅发送原始症状，不附加场景提供的日志文件名")
    args = parser.parse_args()
    if args.max_steps < 0 or args.timeout <= 0:
        parser.error("max-steps 必须非负，timeout 必须为正")
    return asyncio.run(run(args))


if __name__ == "__main__":
    raise SystemExit(main())
