"""消费者必须在工具完成前看到调用；状态保存不能造成重复转发。"""

import asyncio
import json
from threading import Event

import pytest

pytest.importorskip("langgraph")

from experiments.graph_sse import encode_sse, graph_events
from experiments.plan_execute import build_graph, initial_state
from experiments.plan_execute_model import AssessmentOutput, ModelStrategies, PlanOutput


def test_custom_call_visible_while_tool_blocked_and_state_still_accumulates():
    release = Event()
    finished = Event()
    updates, states, events = [], [], []

    async def planner(state):
        return [{"goal": "核对日志", "tool": "read_log", "args": {}}]

    async def assessor(state):
        return {"sufficient": True, "need_replan": False, "can_investigate": True, "gaps": []}

    async def reporter(state):
        assert state["evidence"][0]["observation"] == "x" * 2500
        return "结论"

    def dispatch(name, args):
        if not release.wait(5):
            raise AssertionError("消费者未在工具返回前放行")
        finished.set()
        return "x" * 2500

    async def consume():
        graph = build_graph(planner, assessor, reporter, dispatch)
        async for event in graph_events(graph, initial_state("pending"),
                                         on_update=updates.append, on_state=states.append):
            events.append(event)
            if event["type"] == "tool_call":
                assert not finished.is_set()
                assert not any("executor" in update for update in updates)
                release.set()

    try:
        asyncio.run(asyncio.wait_for(consume(), 8))
    finally:
        release.set()
    assert [e["type"] for e in events] == ["step", "tool_call", "tool_result", "step", "content", "done"]
    call, result = events[1:3]
    assert call["id"] == result["id"] == states[-1]["evidence"][0]["tool_call_id"]
    assert len(result["result"]) == 2000
    assert states[-1]["events"] == events[:-1]
    assert states[-1]["answer"] == "结论"
    assert "executor" in next(u for u in updates if "executor" in u)
    assert json.loads(encode_sse(result)[6:].strip()) == result


def test_graph_error_emits_error_then_done_without_success_content():
    async def planner(state):
        raise TimeoutError("假模型超时")

    async def unused(state):
        raise AssertionError("不应进入后续节点")

    async def consume():
        graph = build_graph(planner, unused, unused)
        return [event async for event in graph_events(graph, initial_state("pending"))]

    events = asyncio.run(consume())
    assert [e["type"] for e in events] == ["error", "done"]
    assert "TimeoutError" in events[0]["message"]


def test_rejected_report_keeps_evidence_but_never_emits_invalid_content():
    async def generate(*, schema, **kwargs):
        if schema is PlanOutput:
            data = {"reason": "核对日志", "plan": [
                {"goal": "核对日志", "tool": "read_log", "args": {}},
            ]}
        elif schema is AssessmentOutput:
            data = {"sufficient": True, "need_replan": False, "can_investigate": False,
                    "gaps": [], "reason": "已有证据"}
        else:
            data = {"facts": [{"text": "无效报告", "evidence_ids": ["E99"]}],
                    "mechanisms": [], "unconfirmed": [], "suggested_validation": []}
        return {"data": data}

    strategies = ModelStrategies(generate)
    updates, states = [], []

    async def consume():
        graph = build_graph(strategies.planner, strategies.assessor, strategies.reporter,
                            lambda name, args: "已取得日志正文")
        return [event async for event in graph_events(graph, initial_state("pending", max_steps=1),
                                                       on_update=updates.append, on_state=states.append)]

    events = asyncio.run(consume())
    assert [e["type"] for e in events] == ["step", "tool_call", "tool_result", "step", "error", "done"]
    assert "报告引用了未执行的证据编号" in events[-2]["message"]
    assert states[-1]["answer"] == ""
    assert states[-1]["evidence"][0]["observation"] == "已取得日志正文"
    assert states[-1]["events"] == events[:3]
    assert events[3]["name"] == "report"
    assert not any("report" in update for update in updates)


def test_cancellation_does_not_emit_done_or_error():
    entered = asyncio.Event()

    async def planner(state):
        entered.set()
        await asyncio.Event().wait()

    async def unused(state):
        raise AssertionError("不应进入后续节点")

    events = []

    async def consume():
        graph = build_graph(planner, unused, unused)
        async for event in graph_events(graph, initial_state("pending")):
            events.append(event)

    async def cancel_request():
        task = asyncio.create_task(consume())
        await asyncio.wait_for(entered.wait(), 2)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(cancel_request())
    assert events == []
