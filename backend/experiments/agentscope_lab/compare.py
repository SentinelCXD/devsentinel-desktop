"""复用共享 fixture 跑 AgentScope 原生/严格参数路径，保存实际输入与执行证据。"""

import argparse
import asyncio
from copy import deepcopy
from datetime import datetime
import hashlib
from importlib.metadata import distributions, version
import json
from pathlib import Path
import platform
import time
from unittest.mock import patch
from zoneinfo import ZoneInfo

from agentscope.agent import Agent, ContextConfig, InjectionConfig, ModelConfig, ReActConfig
from agentscope.credential import OpenAICredential
from agentscope.message import Msg, TextBlock, ToolCallBlock, UserMsg
from agentscope.model import ChatResponse, OpenAIChatModel

from experiments.agentscope_lab.adapter import RawFixtureAgent, make_toolkit
from experiments.fixture_tools import FIXTURE_PATH, FIXTURE_PROMPT, FixtureTools, load_fixture
from experiments.trace_audit import check_results_visible, check_tool_pairs


def text_content(content) -> str:
    if isinstance(content, str):
        return content
    return "".join(b["text"] for b in content if b["type"] == "text")


def block_results(messages: list[dict]) -> list[dict]:
    return [{"id": b["id"], "name": b["name"], "result": text_content(b["output"]),
             "state": b["state"]}
            for m in messages for b in m["content"] if b["type"] == "tool_result"]


def normalize_events(native_events: list[dict]) -> list[dict]:
    """从真实 start/delta/end 重建审计视图，保留原始事件以便交叉核对。"""
    calls, results, normalized = {}, {}, []
    for event in native_events:
        kind, call_id = event["type"], event.get("tool_call_id")
        if kind == "TOOL_CALL_START":
            calls[call_id] = {"type": "tool_call", "id": call_id,
                              "name": event["tool_call_name"], "args": ""}
        elif kind == "TOOL_CALL_DELTA":
            calls[call_id]["args"] += event["delta"]
        elif kind == "TOOL_CALL_END":
            normalized.append(deepcopy(calls[call_id]))
        elif kind == "TOOL_RESULT_START":
            results[call_id] = {"type": "tool_result", "id": call_id,
                                "name": event["tool_call_name"], "result": ""}
        elif kind == "TOOL_RESULT_TEXT_DELTA":
            results[call_id]["result"] += event["delta"]
        elif kind == "TOOL_RESULT_END":
            results[call_id]["state"] = event["state"]
            normalized.append(deepcopy(results[call_id]))
    return normalized


async def run_case(fixture: dict, case: dict, *, strict: bool = True) -> dict:
    tools, wrapper_entries, inputs, responses = FixtureTools(fixture), [], [], []
    model = OpenAIChatModel(
        credential=OpenAICredential(api_key="unused-offline-placeholder"),
        model="fixture-script-v1", stream=False, max_retries=0,
    )

    async def scripted_response(model_name, messages, **kwargs):
        index = len(inputs)
        inputs.append({
            "model": model_name, "messages": [m.model_dump(mode="json") for m in messages],
            "formatted_messages": deepcopy(await model.formatter.format(messages)),
            "tools": deepcopy(kwargs.get("tools")),
        })
        if index < len(case["requests"]):
            request = case["requests"][index]
            content = [ToolCallBlock(id=request["id"], name=request["name"],
                                     input=json.dumps(request["args"], ensure_ascii=False))]
        elif index == len(case["requests"]):
            content = [TextBlock(text=fixture["expected_final_text"])]
        else:
            raise AssertionError("框架产生了固定请求序列以外的模型调用")
        responses.append([b.model_dump(mode="json") for b in content])
        return ChatResponse(content=content, is_last=True)

    agent_class = RawFixtureAgent if strict else Agent
    agent = agent_class(
        name="FixtureInvestigator", system_prompt=FIXTURE_PROMPT, model=model,
        toolkit=make_toolkit(tools, wrapper_entries),
        # 对照仅暴露共享的两项工具与提示，不注入时间、任务或压缩工具。
        injection_config=InjectionConfig(inject_runtime_state=False, timezone="Asia/Shanghai"),
        context_config=ContextConfig(compression_tool_enabled=False),
        react_config=ReActConfig(max_iters=len(case["requests"]) + 2),
        model_config=ModelConfig(max_retries=0),
        **({"fixture_tools": tools} if strict else {}),
    )
    native_events, timings, final = [], [], None
    started = time.perf_counter()
    with patch.object(model, "_call_api", side_effect=scripted_response):
        async for item in agent.reply_stream(
            UserMsg(name="user", content=fixture["question"]), yield_final_msg=True,
        ):
            if isinstance(item, Msg):
                final = item.model_dump(mode="json")
            else:
                native_events.append(item.model_dump(mode="json"))
                timings.append({"seconds": time.perf_counter() - started, "event_index": len(native_events) - 1})
    return {
        "engine": "agentscope_strict" if strict else "agentscope_native", "case": case["name"],
        "inputs": inputs, "scripted_responses": responses,
        "native_events": native_events, "events": normalize_events(native_events), "timings": timings,
        "final_message": final, "state": agent.state.model_dump(mode="json"),
        "attempts": tools.attempts, "body_calls": tools.body_calls,
        "wrapper_entries": wrapper_entries, "raw_checks": getattr(agent, "raw_checks", []),
        "seconds": time.perf_counter() - started,
    }


def audit(run: dict, fixture: dict, case: dict) -> dict:
    """同时核对事件、最终消息、原生模型输入、provider 格式输入和函数体记录。"""
    calls = [e for e in run["events"] if e["type"] == "tool_call"]
    results = [e for e in run["events"] if e["type"] == "tool_result"]
    expected, inputs, final = case["requests"], run["inputs"], run["final_message"]
    valid = [{"name": r["name"], "args": r["args"]} for r in expected if r["expected_valid"]]
    result_rows = [{k: e[k] for k in ("id", "name", "result", "state")} for e in results]
    checks = {
        "calls_have_unique_matching_results": check_tool_pairs(run["events"]),
        "native_events_match_audit_view": normalize_events(run["native_events"]) == run["events"],
        "call_ids_names_and_raw_args_match": len(calls) == len(expected) and all(
            c["id"] == r["id"] and c["name"] == r["name"] and json.loads(c["args"]) == r["args"]
            for c, r in zip(calls, expected)),
        "only_valid_requests_enter_wrapper_and_body": run["body_calls"] == run["wrapper_entries"] == valid,
        "body_execution_count_matches": len(run["body_calls"]) == case["expected_body_executions"],
        "result_outcomes_match": len(results) == len(expected) and all(
            e["state"] == ("success" if r["expected_valid"] else "error") and
            (e["result"] == next(t["fixed_result"] for t in fixture["tools"] if t["name"] == r["name"])
             if r["expected_valid"] else bool(e["result"]))
            for e, r in zip(results, expected)),
        "stored_reply_message_matches_actual_results": block_results(run["state"]["context"]) == result_rows,
        "stream_final_id_matches_stored_reply": final is not None
            and run["state"]["context"][-1]["id"] == final["id"]
            and all(e.get("reply_id", final["id"]) == final["id"] for e in run["native_events"]),
        "finished_normally_with_scripted_text": final is not None and final["finished_reason"] == "completed"
            and text_content(final["content"]) == fixture["expected_final_text"],
        "same_prompt_question_and_tool_schemas": bool(inputs) and all(
            entry["tools"] == FixtureTools(fixture).schemas()
            and [text_content(m["content"]) for m in entry["messages"] if m["role"] == "system"] == [FIXTURE_PROMPT]
            and [text_content(m["content"]) for m in entry["messages"] if m["role"] == "user"] == [fixture["question"]]
            and not any(b["type"] == "hint" for m in entry["messages"] for b in m["content"])
            for entry in inputs),
    }
    native_visible = formatted_visible = len(inputs) == len(expected) + 1
    for index, entry in enumerate(inputs):
        native_visible &= block_results(entry["messages"]) == result_rows[:index]
        provider_messages = [
            {"role": "tool", "tool_call_id": m["tool_call_id"], "content": text_content(m["content"])}
            for m in entry["formatted_messages"] if m["role"] == "tool"
        ]
        formatted_visible &= check_results_visible(provider_messages, results[:index])
    checks["all_results_visible_in_next_native_model_input"] = bool(native_visible)
    checks["all_results_visible_in_next_formatted_model_input"] = bool(formatted_visible)
    if run["engine"] == "agentscope_strict":
        checks["strict_error_text_matches_fixture"] = all(
            e["result"] == r["expected_error"]
            for e, r in zip(results, expected) if not r["expected_valid"])
        checks["raw_validation_matches_fixture"] = len(run["raw_checks"]) == len(expected) and all(
            c["id"] == r["id"] and c["args"] == r["args"] and c["valid"] == r["expected_valid"]
            and (r["expected_valid"] or c["body_calls_before"] == c["body_calls_after"])
            for c, r in zip(run["raw_checks"], expected))
        checks["shared_dispatcher_sees_original_args"] = [
            {"name": a["name"], "args": a["args"]} for a in run["attempts"]
        ] == [{"name": r["name"], "args": r["args"]} for r in expected]
    return checks


def write_json(path: Path, value) -> None:
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def report(summary: dict) -> str:
    lines = ["# AgentScope 共享只读工具对照", "",
             "固定脚本模型、共享问题/schema/工具输出；provider 请求数为 0。", "",
             "| 用例 | 路径 | 请求/结果/函数体执行 | 脚本模型或策略回调 | 检查 |",
             "|---|---|---|---|---|"]
    for row in (summary.get("baseline") or {}).get("runs", []) + summary["runs"]:
        decisions = row.get("model_calls", row.get("decision_calls"))
        lines.append(f"| {row['case']} | {row['engine']} | {row['requests']}/{row['results']}/{row['body_calls']} "
                     f"| {decisions} | {'通过' if row['passed'] else '失败'} |")
    lines += ["", "图版的回调包含 planner/assessor/reporter，与聊天模型轮数语义不同。", "",
              "原生路径先修复参数，再由框架校验；strict 路径在修复前按共享 schema 校验原始 JSON。",
              "numeric_string 探针保留原生字符串转整数后执行，以及 strict 拒绝执行的实际轨迹。",
              "错误也必须按调用 ID 关联，完整结果同时检查原生模型输入与 formatter 输出。", "",
              "完整调用记录在 state.context；本锁定版本的流尾 Msg 仅含最后一轮文本。",
              "全部结果、版本、输入快照与探针见 summary.json 及其 trace 引用。", "",
              "fixture SHA-256: " + summary["fixture_sha256"], "",
              "版本：" + json.dumps(summary["versions"], ensure_ascii=False), "",
              "这项实验验证编排契约，不测诊断质量、真实模型自主修正、性能排名或生产恢复。", ""]
    return "\n".join(lines)


async def run(output: Path, baseline_dir: Path | None) -> int:
    if version("agentscope") != "2.0.13":
        raise RuntimeError("本适配器的私有扩展点只验证过 AgentScope 2.0.13")
    fixture = load_fixture()
    fixture_hash = hashlib.sha256(FIXTURE_PATH.read_bytes()).hexdigest()
    baseline = None
    if baseline_dir:
        baseline = json.loads((baseline_dir / "summary.json").read_text(encoding="utf-8"))
        if baseline["fixture_sha256"] != fixture_hash or not all(r["passed"] for r in baseline["runs"]):
            raise ValueError("基线的 fixture 或验收状态不符合本次对照")
    output.mkdir(parents=True, exist_ok=False)
    write_json(output / "fixture.json", fixture)
    summary = {
        "mode": "scripted_model_fixed_tools_no_provider_requests", "python": platform.python_version(),
        "fixture_sha256": fixture_hash, "system_prompt": FIXTURE_PROMPT,
        "versions": {p: version(p) for p in ("agentscope", "openai", "mcp", "jsonschema", "json-repair")},
        "baseline_dir": str(baseline_dir) if baseline_dir else None, "baseline": baseline,
        "runs": [], "probes": [],
    }
    for case in fixture["cases"]:
        for strict in (False, True):
            entry = await run_case(fixture, case, strict=strict)
            entry["checks"] = audit(entry, fixture, case)
            filename = f"{case['name']}_{entry['engine']}.json"
            write_json(output / filename, entry)
            summary["runs"].append({
                "case": case["name"], "engine": entry["engine"], "trace": filename,
                "requests": len(case["requests"]), "results": sum(e["type"] == "tool_result" for e in entry["events"]),
                "body_calls": len(entry["body_calls"]), "model_calls": len(entry["inputs"]),
                "passed": all(entry["checks"].values()), "checks": entry["checks"],
            })
    # 框架类型修复与原始 fixture 契约的差异单列，不能算作主用例的成功执行。
    for strict in (False, True):
        probe = {"name": "numeric_string", "requests": [{
            "id": "numeric_string_01", "name": "read_log",
            "args": {"service": "order-service", "max_lines": "20"}, "expected_valid": False,
        }], "expected_body_executions": 0}
        probe["requests"][0]["expected_error"] = FixtureTools(fixture)(
            "read_log", probe["requests"][0]["args"],
        )
        entry = await run_case(fixture, probe, strict=strict)
        if strict:
            entry["checks"] = audit(entry, fixture, probe)
        else:
            repaired = [{"name": "read_log", "args": {"service": "order-service", "max_lines": 20}}]
            entry["checks"] = {
                "observed_native_type_repair": entry["wrapper_entries"] == entry["body_calls"] == repaired,
                "results_paired": check_tool_pairs(entry["events"]),
                "repaired_result_visible_in_next_input": block_results(entry["inputs"][1]["messages"]) == [
                    {k: e[k] for k in ("id", "name", "result", "state")}
                    for e in entry["events"] if e["type"] == "tool_result"],
            }
        filename = f"numeric_string_{entry['engine']}.json"
        write_json(output / filename, entry)
        summary["probes"].append({"engine": entry["engine"], "trace": filename,
                                  "wrapper_entries": entry["wrapper_entries"], "body_calls": entry["body_calls"],
                                  "passed": all(entry["checks"].values()), "checks": entry["checks"],
                                  "results": [e for e in entry["events"] if e["type"] == "tool_result"]})
    summary["passed"] = all(r["passed"] for r in summary["runs"] + summary["probes"])
    write_json(output / "summary.json", summary)
    (output / "report.md").write_text(report(summary), encoding="utf-8")
    frozen = sorted(f"{d.metadata['Name']}=={d.version}" for d in distributions() if d.metadata["Name"])
    (output / "requirements.freeze.txt").write_text("\n".join(frozen) + "\n", encoding="utf-8")
    print(json.dumps({"passed": summary["passed"], "runs": [
        {k: row[k] for k in ("case", "engine", "requests", "results", "body_calls", "model_calls", "passed")}
        for row in summary["runs"]
    ], "probes": [{"engine": p["engine"], "body_calls": len(p["body_calls"]), "passed": p["passed"]}
                  for p in summary["probes"]]}, ensure_ascii=False, indent=2))
    print(f"产物：{output}")
    return 0 if summary["passed"] else 1


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-dir", type=Path)
    parser.add_argument("--baseline-dir", type=Path)
    args = parser.parse_args()
    output = args.output_dir or Path(__file__).resolve().parents[2] / "eval/runs" / (
        datetime.now(ZoneInfo("Asia/Shanghai")).strftime("%Y%m%d_%H%M%S_%f") + "_agentscope_compare"
    )
    return asyncio.run(run(output, args.baseline_dir))


if __name__ == "__main__":
    raise SystemExit(main())
