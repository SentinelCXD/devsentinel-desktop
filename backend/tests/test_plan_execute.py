"""图实验验证真实控制流，外部策略与工具用确定性替身。"""

import asyncio
from copy import deepcopy

import pytest

pytest.importorskip("langgraph")

from experiments.plan_execute import build_graph, execute_one, initial_state, review_update


def item(tool="search_code", **args):
    return {"goal": "核对现场", "tool": tool, "args": args}


def assessment(**updates):
    return {"sufficient": False, "need_replan": False, "can_investigate": True,
            "gaps": ["运行版本"], **updates}


@pytest.mark.parametrize("result", ["src/db.py: while True", "[错误] 参数校验失败"])
def test_executor_preserves_input_and_pairs_new_observations(result):
    state = initial_state("pending")
    state["plan"] = [item(query="insert_order"), item("git_log", max_count=8)]
    state["evidence"] = [{"observation": "旧结果"}]
    before = deepcopy(state)
    calls = []

    def dispatch(name, args):
        calls.append((name, args))
        return result

    update = asyncio.run(execute_one(state, dispatch))
    assert state == before
    assert calls == [("search_code", {"query": "insert_order"})]
    assert update["plan"] == before["plan"][1:]
    assert update["steps_used"] == 1
    assert len(update["evidence"]) == 1
    assert update["evidence"][0]["observation"] == result
    call, returned = update["events"]
    assert call["id"] == returned["id"] == update["evidence"][0]["tool_call_id"]


@pytest.mark.parametrize("budget, has_plan", [(0, True), (2, False)])
def test_executor_preconditions_never_dispatch(budget, has_plan):
    state = initial_state("pending", max_steps=budget)
    state["plan"] = [item(query="insert_order")] if has_plan else []
    calls = []
    with pytest.raises(ValueError):
        asyncio.run(execute_one(state, lambda *args: calls.append(args)))
    assert calls == []


@pytest.mark.parametrize("previous, result, expected", [
    ({"git_log": 1}, "[错误] 读取失败", {"git_log": 1, "search_code": 1}),
    ({"search_code": 1, "git_log": 1}, "[错误] 读取失败", {"search_code": 2, "git_log": 1}),
    ({"search_code": 1, "git_log": 1}, "找到源码", {"search_code": 0, "git_log": 1}),
    ({"search_code": 1, "git_log": 1}, "[未命中]", {"search_code": 0, "git_log": 1}),
])
def test_failure_history_tracks_each_tool_without_mutating_input(previous, result, expected):
    state = initial_state("pending")
    state["plan"] = [item(query="insert_order")]
    state["tool_failures"] = deepcopy(previous)
    before = deepcopy(state)

    update = asyncio.run(execute_one(state, lambda name, args: result))

    assert update["tool_failures"] == expected
    assert state == before


@pytest.mark.parametrize("remaining, changes, expected", [
    (True, {"need_replan": True}, "planner"),
    (True, {}, "executor"),
    (False, {}, "planner"),
    (True, {"need_replan": True, "can_investigate": False}, "report"),
])
def test_review_handles_plan_and_available_investigation(remaining, changes, expected):
    state = initial_state("pending")
    state["plan"] = [item(query="insert_order")] if remaining else []
    assert review_update(state, assessment(**changes))["next_node"] == expected


def test_budget_stops_replanning_without_confirming_root_cause():
    state = initial_state("pending", max_steps=1)
    state["steps_used"] = 1
    update = review_update(state, assessment(need_replan=True))
    assert update["next_node"] == "report"
    assert update["stop_reason"] == "step_limit"
    assert update["conclusion_status"] == "insufficient"
    supported = review_update(state, assessment(sufficient=True))
    assert supported["conclusion_status"] == "supported"


def test_same_graph_replans_and_appends_only_new_records():
    planner_inputs, assessor_inputs, calls = [], [], []

    async def planner(state):
        planner_inputs.append(deepcopy(state))
        if not state["evidence"]:
            return [item(query="insert_order"), item(query="POOL_MAX")]
        return [item("git_log", max_count=8)]

    async def assessor(state):
        assessor_inputs.append(deepcopy(state))
        return assessment(need_replan=len(state["evidence"]) == 1,
                          can_investigate=len(state["evidence"]) == 1)

    async def reporter(state):
        return f"候选机制；未确认项：{'、'.join(state['gaps'])}"

    def dispatch(name, args):
        calls.append((name, args))
        return "[错误] 未取得运行版本" if name == "git_log" else "发现重试循环"

    graph = build_graph(planner, assessor, reporter, dispatch)
    result = asyncio.run(graph.ainvoke(initial_state("pending")))
    assert calls == [("search_code", {"query": "insert_order"}), ("git_log", {"max_count": 8})]
    assert len(planner_inputs) == 2
    assert planner_inputs[1]["plan"][0]["args"] == {"query": "POOL_MAX"}
    assert planner_inputs[1]["evidence"] == assessor_inputs[0]["evidence"]
    assert planner_inputs[1]["gaps"] == ["运行版本"]
    assert len(result["evidence"]) == result["steps_used"] == 2
    assert [e["type"] for e in result["events"]] == [
        "step", "tool_call", "tool_result", "step", "tool_call", "tool_result", "step", "content",
    ]
    assert result["conclusion_status"] == "insufficient"
    assert result["stop_reason"] == "no_available_investigation"


@pytest.mark.parametrize("budget, empty_plan, reason", [
    (0, False, "step_limit"), (3, True, "no_executable_plan"),
])
def test_graph_stops_without_tools_when_no_execution_is_possible(budget, empty_plan, reason):
    calls = []

    async def planner(state):
        return [] if empty_plan else [item(query="insert_order")]

    async def assessor(state):
        raise AssertionError("没有工具结果时不应进行执行后评估")

    async def reporter(state):
        return "证据不足"

    graph = build_graph(planner, assessor, reporter, lambda *args: calls.append(args))
    result = asyncio.run(graph.ainvoke(initial_state("pending", max_steps=budget)))
    assert calls == []
    assert result["stop_reason"] == reason
    assert result["conclusion_status"] == "insufficient"


def test_repeated_replanning_reaches_tool_budget_and_still_reports():
    async def planner(state):
        return [item(query=f"query-{state['steps_used']}")]

    async def assessor(state):
        return assessment(need_replan=True)

    async def reporter(state):
        return "预算耗尽，证据不足"

    calls = []
    def dispatch(name, args):
        calls.append((name, args))
        return "[未命中]"

    state = initial_state("pending", max_steps=6)
    graph = build_graph(planner, assessor, reporter, dispatch)
    result = asyncio.run(graph.ainvoke(
        state, config={"recursion_limit": 4 * state["max_steps"] + 4},
    ))
    assert len(calls) == result["steps_used"] == 6
    assert result["stop_reason"] == "step_limit"
    assert result["conclusion_status"] == "insufficient"
    assert result["answer"] == "预算耗尽，证据不足"


def test_existing_plan_skips_disabled_tool_without_replanning_or_spending_budget():
    calls, plans = [], []

    async def planner(state):
        plans.append(deepcopy(state))
        return [item(query="insert_order"), item("git_log", max_count=8),
                item(query="while True"), item(query="retry"),
                item("git_show", commit="98e6bb8")]

    async def assessor(state):
        return assessment(need_replan=False, can_investigate=True)

    async def reporter(state):
        return "预算耗尽，保留缺口"

    def dispatch(name, args):
        calls.append((name, args))
        return "[错误] 读取失败" if name == "search_code" else "成功"

    graph = build_graph(planner, assessor, reporter, dispatch)
    result = asyncio.run(graph.ainvoke(initial_state("pending", max_steps=4)))
    assert calls == [
        ("search_code", {"query": "insert_order"}), ("git_log", {"max_count": 8}),
        ("search_code", {"query": "while True"}), ("git_show", {"commit": "98e6bb8"}),
    ]
    assert len(plans) == 1  # 后续直接走 executor，不能依赖重新进入 planner 才过滤。
    assert result["steps_used"] == len(result["evidence"]) == 4
    assert result["tool_failures"] == {"search_code": 2, "git_log": 0, "git_show": 0}
    assert len([e for e in result["events"] if e["type"] == "tool_call"]) == 4
    assert result["stop_reason"] == "step_limit"


@pytest.mark.parametrize("can_investigate, target", [(True, "planner"), (False, "report")])
def test_review_handles_plan_emptied_by_disabled_tools(can_investigate, target):
    state = initial_state("pending")
    state["tool_failures"] = {"search_code": 2}
    state["plan"] = [item(query="retry")]
    before = deepcopy(state)
    update = review_update(state, assessment(can_investigate=can_investigate))
    assert update["plan"] == []
    assert update["next_node"] == target
    assert state == before


def test_plan_guard_rejects_disabled_tools_even_with_custom_planner():
    calls = []

    async def planner(state):
        return [item(query="retry")]

    async def assessor(state):
        raise AssertionError("没有执行工具时不应调用执行后评估")

    async def reporter(state):
        return "没有可执行的新计划，证据不足"

    state = initial_state("pending")
    state["tool_failures"] = {"search_code": 2}
    graph = build_graph(planner, assessor, reporter, lambda *args: calls.append(args))
    result = asyncio.run(graph.ainvoke(state))
    assert calls == []
    assert result["steps_used"] == 0
    assert result["tool_failures"]["search_code"] == 2
    assert result["stop_reason"] == "no_executable_plan"


def test_executor_skips_disabled_prefix_and_only_counts_actual_dispatch():
    state = initial_state("pending")
    state["plan"] = [item(query="retry"), item("git_show", commit="98e6bb8")]
    state["tool_failures"] = {"search_code": 2}
    state["steps_used"] = 3
    before = deepcopy(state)
    calls = []

    def dispatch(name, args):
        calls.append((name, args))
        return "提交内容"

    update = asyncio.run(execute_one(state, dispatch))
    assert calls == [("git_show", {"commit": "98e6bb8"})]
    assert update["steps_used"] == 4
    assert update["plan"] == []
    assert len(update["evidence"]) == 1
    assert len(update["events"]) == 2
    assert update["tool_failures"]["search_code"] == 2
    assert state == before
