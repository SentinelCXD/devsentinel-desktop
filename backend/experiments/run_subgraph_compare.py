"""固定合成现场，对照真实手写单Agent与调用私有调查子图的父图。"""

import argparse
import asyncio
from contextlib import ExitStack
from copy import deepcopy
from datetime import datetime
from hashlib import sha256
from importlib.metadata import version
import json
from pathlib import Path
import time
from types import SimpleNamespace
from unittest.mock import patch

from experiments.fixture_tools import FixtureTools, load_fixture
from experiments.subgraph_diagnosis import Diagnosis, REPORT_PROMPT, build_graph
from experiments.token_meter import TokenMeter
from experiments.trace_audit import check_tool_pairs

FIXTURE = Path(__file__).parent / "fixtures/delegated_diagnosis_v1.json"


def write_json(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


async def run_engine(engine, create, model, directory, *, budget=12000):
    from services.agent import investigator, loop
    from services.agent.orchestrator import DiagnosisRuntime

    fixture, events, state, nodes = load_fixture(FIXTURE), [], {}, []
    last_finish = None
    async def boundary(**kwargs):
        nonlocal last_finish
        response = await create(**kwargs)
        last_finish = response.choices[0].finish_reason
        return response
    tools, meter = FixtureTools(fixture), TokenMeter(boundary, budget, max_output_tokens=700)
    started, error, decision = time.perf_counter(), None, None
    with ExitStack() as stack:
        stack.enter_context(patch.dict("os.environ", {"DEVSENTINEL_DATA_DIR": str(directory / "data")}))
        try:
            async with asyncio.timeout(120):
                if engine == "single":
                    proxy = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=meter)))
                    for name, value in (("client", proxy), ("call_tool", tools), ("tool_schemas", tools.schemas),
                                        ("build_system_prompt", lambda: REPORT_PROMPT)):
                        stack.enter_context(patch.object(loop, name, value))
                    stack.enter_context(patch.object(loop.mcp_manager, "schemas", return_value=[]))
                    async for event in loop.agent_loop(fixture["question"], max_steps=6):
                        events.append(event)
                    if any(row["type"] == "error" for row in events):
                        raise RuntimeError(meter.calls[-1].get("error", "单Agent返回错误事件"))
                    answer = "".join(row["text"] for row in events if row["type"] == "content")
                else:
                    stack.enter_context(patch.object(investigator, "call_tool", tools))
                    stack.enter_context(patch.object(investigator, "tool_schemas", tools.schemas))
                    runtime = DiagnosisRuntime("subgraph-lab", "subgraph-run", fixture["question"], meter, budget=budget)
                    # 共用SDK边界计量；父/子阶段是数据库记录，避免把父总结漏出成本。
                    async def tracked(stage, **kwargs):
                        meter.stage = stage
                        return await original_request(stage, **{**kwargs, "model": model})
                    original_request = runtime.request
                    runtime.request = tracked
                    graph = build_graph(runtime)
                    state = {"question": fixture["question"], "parent_private": "parent-private-context",
                             "delegation": {}, "retrieved": [], "answer": ""}
                    async for namespace, update in graph.astream(state, stream_mode="updates", subgraphs=True):
                        nodes.append({"namespace": list(namespace), "update": deepcopy(update)})
                        if not namespace:
                            for value in update.values():
                                state.update(value)
                    answer = state["answer"]
                    assert runtime.store.usage(runtime.run_id)["total_tokens"] == meter.summary()["total_tokens"]
                if last_finish != "stop":
                    raise ValueError("最终模型输出未正常完成")
                decision = Diagnosis.model_validate_json(answer).model_dump()
                if not any(decision["quote"] in row["result"] for row in tools.attempts):
                    raise ValueError("报告引文不在实际工具原文中")
        except Exception as exc:
            error = f"{type(exc).__name__}: {str(exc)[:300]}"
    summary = {"engine": engine, **meter.summary(), "seconds": time.perf_counter()-started,
               "tool_body_executions": len(tools.body_calls), "error": error,
               "decision": decision, "candidate_label_matches": decision is not None and all(
                   decision[key] == fixture["expected"][key] for key in ("root_cause", "status")),
               "tool_pairs_valid": check_tool_pairs(events) if engine == "single" else None,
               "end_to_end_scope": "编排、工具、证据存取、模型与原始轨迹采集；不含导入及结果文件保存"}
    write_json(directory / "trace.json", {"summary": summary, "sdk_calls": meter.calls,
        "tool_attempts": tools.attempts, "events": events, "nodes": nodes, "final_state": state})
    return summary


async def run(args):
    from openai import AsyncOpenAI
    from services.llm.client import provider

    output = args.output_dir
    output.mkdir(parents=True, exist_ok=False)
    write_json(output / "protocol.json", {"model": provider.model, "provider": provider.name,
        "fixture_sha256": sha256(FIXTURE.read_bytes()).hexdigest(), "fixture": load_fixture(FIXTURE),
        "common_report_prompt": REPORT_PROMPT, "temperature": 0, "output_limit": 700,
        "budget_per_run": 12000, "repeats": args.repeats, "sdk_retries": 0,
        "versions": {key: version(key) for key in ("langgraph", "langchain-core", "openai")},
        "limits": ["固定委派拓扑，父图使用一个包装子图节点复用既有私有调查循环；不是生产迁移。",
                   "子调查阶段提示、上下文形状及最终报告调用次数不同，差异是本次观察对象。",
                   "只有一个合成故障；候选标签匹配与逐字引文检查需人工复核，不作为稳定准确率。",
                   "LangGraph当前文档无1.2.25专版，按本地安装版本执行验证；无checkpoint或审批恢复。"]})
    rows = []
    async with AsyncOpenAI(api_key=provider.api_key, base_url=provider.base_url, max_retries=0, timeout=35) as client:
        async def create(**kwargs):
            return await client.chat.completions.create(**{**kwargs, "model": provider.model})
        for repeat in range(args.repeats):
            for engine in (("single", "subgraph") if repeat % 2 == 0 else ("subgraph", "single")):
                directory = output / f"{repeat+1}-{engine}"
                directory.mkdir()
                row = await run_engine(engine, create, provider.model, directory)
                rows.append(row)
                print(f"{repeat+1}-{engine}: tokens={row['total_tokens']} seconds={row['seconds']:.2f} error={row['error']}", flush=True)
                if row["error"] is not None:
                    break
            if rows[-1]["error"] is not None:
                break
    write_json(output / "summary.json", {"runs": rows, "real_model_requests": sum(row["sdk_requests"] for row in rows)})
    return 0 if all(row["error"] is None and row["usage_complete"] for row in rows) else 1


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-dir", type=Path, default=Path("eval/runs") / (datetime.now().strftime("%Y%m%d_%H%M%S") + "_subgraph_compare"))
    parser.add_argument("--repeats", type=int, choices=range(1, 4), default=3)
    raise SystemExit(asyncio.run(run(parser.parse_args())))
