"""隔离运行图版 SSE：固定历史输入验证 UI，或显式选择真实模型与工具。"""

import argparse
import asyncio
from collections import Counter
from copy import deepcopy
from datetime import datetime
import json
from pathlib import Path
import time
from uuid import uuid4
from zoneinfo import ZoneInfo

from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import StreamingResponse
from pydantic import BaseModel

from experiments.graph_sse import encode_sse, graph_events
from experiments.plan_execute import build_graph, existing_dispatch, initial_state
from experiments.plan_execute_model import ModelStrategies
from experiments.run_plan_execute import check_trace, write_json

ROOT = Path(__file__).resolve().parents[1] / "eval/runs/20261209_sse_mapping"


class RecordedInputs:
    """只替换模型和工具边界，仍由实际图执行路由、reducer 与 custom 发送。"""

    def __init__(self, baseline: Path, delay: float):
        self.models = json.loads((baseline / "model_calls.json").read_text())
        self.tools = json.loads((baseline / "tool_trace.json").read_text())
        self.model_index = self.tool_index = 0
        self.delay = delay

    async def generate(self, *, schema, **kwargs):
        row = self.models[self.model_index]
        data = schema.model_validate(row["output"]).model_dump()
        self.model_index += 1
        await asyncio.sleep(0.05)
        return {"data": deepcopy(data), "usage": row.get("usage")}

    def dispatch(self, name, args):
        row = self.tools[self.tool_index]
        if (name, args) != (row["name"], row["args"]):
            raise ValueError("本次工具请求与固定轨迹不符")
        self.tool_index += 1
        time.sleep(self.delay)
        return row["result"]


async def run_events(args, question: str):
    run_id = datetime.now(ZoneInfo("Asia/Shanghai")).strftime("%Y%m%d_%H%M%S") + "_" + uuid4().hex[:8]
    output = args.output_dir / run_id
    output.mkdir(parents=True)
    recorded = None if args.live else RecordedInputs(args.baseline, args.delay)
    strategies = ModelStrategies() if args.live else ModelStrategies(recorded.generate)
    dispatch_impl = existing_dispatch if args.live else recorded.dispatch
    events, nodes, calls, timings = [], [], [], []
    state = initial_state(question, max_steps=args.max_steps)
    started = time.monotonic()

    def dispatch(name, arguments):
        begin = time.monotonic() - started
        result = dispatch_impl(name, arguments)
        calls.append({"name": name, "args": deepcopy(arguments), "result": result,
                      "started": begin, "finished": time.monotonic() - started})
        return result

    def save_state(value):
        nonlocal state
        state = deepcopy(value)

    graph = build_graph(strategies.planner, strategies.assessor, strategies.reporter, dispatch)
    write_json(output / "input.json", {"question": question, "max_steps": args.max_steps})
    mode = "live_model_and_tools" if args.live else "recorded_model_and_tool_inputs"
    write_json(output / "origin.json", {"mode": mode, "baseline": str(args.baseline),
                                        "artificial_tool_delay": 0 if args.live else args.delay})
    try:
        async with asyncio.timeout(args.timeout):
            async for event in graph_events(graph, state, on_update=lambda p: nodes.append(deepcopy(p)),
                                             on_state=save_state):
                events.append(deepcopy(event))
                timings.append({"seconds": time.monotonic() - started, "event": deepcopy(event)})
                yield event
    except TimeoutError:
        for event in ({"type": "error", "code": "timeout", "message": "实验超过执行时限", "retryable": False},
                      {"type": "done"}):
            events.append(event)
            timings.append({"seconds": time.monotonic() - started, "event": event})
            yield event
    finally:
        write_json(output / "state.json", state)
        write_json(output / "events.json", events)
        write_json(output / "timings.json", timings)
        write_json(output / "nodes.json", nodes)
        write_json(output / "tool_trace.json", calls)
        write_json(output / "model_calls.json", strategies.model_calls)
        (output / "events.sse").write_text("".join(map(encode_sse, events)), encoding="utf-8")
        checks = check_trace(state, calls, events)
        checks["custom_matches_state_events"] = [e for e in events if e["type"] not in {"done", "error"}] == state["events"]
        checks["done_once"] = sum(e["type"] == "done" for e in events) == 1
        if recorded is not None:
            checks["all_recorded_inputs_consumed"] = (recorded.model_index == len(recorded.models)
                                                       and recorded.tool_index == len(recorded.tools))
        write_json(output / "summary.json", {"mode": mode, "checks": checks,
            "event_counts": dict(Counter(e["type"] for e in events)),
            "stop_reason": state["stop_reason"], "conclusion_status": state["conclusion_status"],
            "stream_done": bool(events and events[-1]["type"] == "done"),
            "has_error": any(e["type"] == "error" for e in events)})
        print(f"实验产物：{output}", flush=True)


def create_app(args):
    """独立实验进程复用既有请求路径，生产 server 和前端文件保持原样。"""
    app = FastAPI(title="DevSentinel graph SSE experiment")
    app.add_middleware(CORSMiddleware, allow_origins=["http://localhost:5173", "http://127.0.0.1:5173"],
                       allow_methods=["POST"], allow_headers=["Content-Type"])
    expected = json.loads((args.baseline / "input.json").read_text())["question"]

    class Request(BaseModel):
        messages: list[dict]
        mock_error: str | None = None

    @app.post("/api/agent/diagnose_agent")
    async def diagnose(req: Request):
        question = next((m.get("content", "") for m in reversed(req.messages) if m.get("role") == "user"), "")
        if not args.live and question != expected:
            raise HTTPException(400, detail={"code": "fixture_input", "message": "固定轨迹实验须使用 baseline/input.json 中的完整 question", "retryable": False})

        async def body():
            async for event in run_events(args, question):
                yield encode_sse(event)

        return StreamingResponse(body(), media_type="text/event-stream")

    return app


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--baseline", type=Path, default=ROOT / "baseline")
    parser.add_argument("--output-dir", type=Path, default=ROOT / "runs")
    parser.add_argument("--max-steps", type=int, default=8)
    parser.add_argument("--delay", type=float, default=2.0)
    parser.add_argument("--timeout", type=float, default=300)
    parser.add_argument("--live", action="store_true", help="真实模型与工具；默认使用记录的边界输入")
    parser.add_argument("--serve", action="store_true")
    parser.add_argument("--port", type=int, default=8000)
    args = parser.parse_args()
    if args.serve:
        import uvicorn
        uvicorn.run(create_app(args), host="127.0.0.1", port=args.port)
    else:
        question = json.loads((args.baseline / "input.json").read_text())["question"]

        async def consume():
            async for event in run_events(args, question):
                print(encode_sse(event), end="", flush=True)

        asyncio.run(consume())


if __name__ == "__main__":
    main()
