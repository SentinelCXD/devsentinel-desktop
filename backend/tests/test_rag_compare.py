"""固定检索触发方式，其余协议与只读边界用假模型核对。"""

import asyncio
from types import SimpleNamespace

import pytest

from rag.compare_retrieval import run_case


def response(content="回答", name=None, arguments=None):
    calls = [SimpleNamespace(id="call_1", function=SimpleNamespace(name=name, arguments=arguments))] if name else None
    return SimpleNamespace(
        choices=[SimpleNamespace(message=SimpleNamespace(content=content, tool_calls=calls), finish_reason="stop")],
        usage=SimpleNamespace(total_tokens=100),
    )


def run(mode, script):
    invocations = []

    async def create(**kwargs):
        return script.pop(0)

    def execute(arguments):
        invocations.append(arguments)
        return {"result": "[检索结果] 已提供片段", "raw_hits": []}

    case = asyncio.run(run_case(mode, "固定问题", "fake-model", create, execute,
                               {"type": "function", "function": {"name": "search_docs"}}))
    return case, invocations


def test_fixed_prefetch_is_application_action_and_reaches_first_model_request():
    case, calls = run("fixed_first", [response()])
    assert calls == [{"query": "固定问题", "top_k": 3}]
    assert case["events"][0]["origin"] == "application"
    messages = case["requests"][0]["messages"]
    assert messages[-2]["tool_calls"][0]["id"] == messages[-1]["tool_call_id"]
    assert messages[-1]["content"] == "[检索结果] 已提供片段"


def test_on_demand_may_answer_without_tool_and_receives_same_prompt_and_schema():
    fixed, _ = run("fixed_first", [response()])
    automatic, calls = run("on_demand", [response()])
    assert calls == []
    assert len(automatic["requests"][0]["messages"]) == 2
    for key in ("model", "temperature", "max_tokens", "tools", "tool_choice"):
        assert fixed["requests"][0][key] == automatic["requests"][0][key]
    assert fixed["requests"][0]["messages"][:2] == automatic["requests"][0]["messages"]


@pytest.mark.parametrize("name,arguments", [
    ("draft_ticket", '{}'), ("search_docs", '{broken'),
])
def test_unavailable_tool_and_invalid_json_are_not_executed(name, arguments):
    case, calls = run("on_demand", [response("", name, arguments), response()])
    assert calls == []
    assert case["requests"][1]["messages"][-1]["content"].startswith("[错误]")
    assert case["requests"][1]["messages"][-1]["tool_call_id"] == "call_1"


def test_repeated_prefetch_arguments_do_not_execute_again():
    case, calls = run("fixed_first", [
        response("", "search_docs", '{"query":"固定问题","top_k":3}'), response(),
    ])
    assert len(calls) == 1
    tool_events = [e for e in case["events"] if e["type"] == "tool"]
    assert len(tool_events) == 2
    assert tool_events[1]["result"].startswith("[错误] 相同参数已经执行")
