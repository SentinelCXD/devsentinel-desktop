"""固定模型输出验证规划校验、证据回传和独立事件核对。"""

import asyncio
from copy import deepcopy
import json

import pytest

pytest.importorskip("langgraph")

from experiments.plan_execute import initial_state
from experiments.plan_execute_model import ModelStrategies, filter_plan
from experiments.run_plan_execute import check_trace


def action(tool="search_code", **args):
    return {"goal": "核对缺口", "tool": tool, "args": args}


def test_filter_normalizes_defaults_and_rejects_duplicates_and_invalid_arguments():
    state = initial_state("pending")
    state["evidence"] = [{"tool": "search_code", "args": {"query": "insert_order"},
                          "observation": "[错误] 上次执行失败"}]
    candidates = [action(query="insert_order", max_lines=30),
                  action(query="while True"), action(query="while True", max_lines=30),
                  action(query="new", invented_flag=True),
                  action("git_show", commit="HEAD~1"),
                  action("draft_ticket", title="不能在本实验执行")]
    plan, rejected = filter_plan(candidates, state)
    assert plan == [{"goal": "核对缺口", "tool": "search_code",
                     "args": {"query": "while True", "max_lines": 30}}]
    assert len(rejected) == 5


def test_git_show_requires_hash_from_executed_git_log_not_earlier_plan():
    state = initial_state("pending")
    candidates = [action("git_log"), action("git_show", commit="98e6bb8")]
    plan, rejected = filter_plan(candidates, state)
    assert [item["tool"] for item in plan] == ["git_log"]
    assert len(rejected) == 1
    state["evidence"] = [{"tool": "git_log", "args": {},
                          "observation": "[git log]\n98e6bb8 add retry for db insert"}]
    plan, rejected = filter_plan([action("git_show", commit="98e6bb8")], state)
    assert plan[0]["args"]["commit"] == "98e6bb8"
    assert rejected == []


def test_new_plan_filters_tool_disabled_by_consecutive_failures():
    state = initial_state("pending")
    state["tool_failures"] = {"search_code": 2}
    plan, rejected = filter_plan([action(query="new query"), action("git_log")], state)
    assert [item["tool"] for item in plan] == ["git_log"]
    assert len(rejected) == 1
    assert "已停用" in rejected[0]["reason"]


@pytest.mark.parametrize("budget", [0, 1])
def test_plan_never_exceeds_remaining_budget(budget):
    state = initial_state("pending", max_steps=budget)
    plan, _ = filter_plan([action(query="one"), action(query="two")], state)
    assert len(plan) == budget


def test_planner_sends_replanning_context_and_only_returns_new_plan():
    requests = []

    async def generate(**kwargs):
        requests.append(kwargs)
        return {"data": {"reason": "根据实际结果转查相关提交", "plan": [action("git_log")]}}

    strategy = ModelStrategies(generate)
    state = initial_state("pending")
    state["plan"] = [action(query="POOL_MAX")]
    state["gaps"] = ["可疑变更"]
    state["evidence"] = [{"tool": "search_code", "args": {"query": "insert_order"},
                          "observation": "源码存在重试循环"}]
    before = deepcopy(state)
    plan = asyncio.run(strategy.planner(state))
    payload = json.loads(requests[0]["history"][0]["content"])
    assert payload["evidence"] == state["evidence"]
    assert payload["plan"] == state["plan"]
    assert payload["gaps"] == state["gaps"]
    assert '"required"' in requests[0]["system_prompt"]
    assert '"reason"' in requests[0]["system_prompt"]
    assert "events" not in payload
    assert {entry["name"] for entry in payload["available_tools"]} == {
        "read_log", "search_code", "git_log", "git_show", "search_docs",
    }
    assert plan[0]["tool"] == "git_log"
    assert state == before


def test_exhausted_budget_does_not_call_planning_model():
    async def generate(**kwargs):
        raise AssertionError("不应再请求模型生成计划")

    assert asyncio.run(ModelStrategies(generate).planner(initial_state("pending", max_steps=0))) == []


@pytest.mark.parametrize("citation, raises", [("E1", False), ("E999", True)])
def test_report_preserves_gaps_and_validates_evidence_ids(citation, raises):
    async def generate(**kwargs):
        return {"data": {
            "facts": [{"text": "源码含循环", "evidence_ids": [citation]}],
            "mechanisms": [], "unconfirmed": [], "suggested_validation": ["核对部署版本"],
        }}

    state = initial_state("pending")
    state["gaps"] = ["实际部署版本"]
    state["evidence"] = [{"evidence_id": "E1"}]
    if raises:
        with pytest.raises(ValueError, match="未执行的证据"):
            asyncio.run(ModelStrategies(generate).reporter(state))
    else:
        report = asyncio.run(ModelStrategies(generate).reporter(state))
        assert "尚未确认当前请求的根因" in report
        assert "实际部署版本" in report


def test_event_audit_checks_actual_dispatch_and_detects_missing_or_duplicate_results():
    state = initial_state("pending")
    state.update(steps_used=1, answer="候选原因", evidence=[{
        "evidence_id": "E1", "tool_call_id": "c1", "tool": "search_code",
        "args": {"query": "insert_order"}, "observation": "源码结果",
    }])
    actual = [{"name": "search_code", "args": {"query": "insert_order"}, "result": "源码结果"}]
    events = [
        {"type": "tool_call", "id": "c1", "name": "search_code", "args": '{"query":"insert_order"}'},
        {"type": "tool_result", "id": "c1", "name": "search_code", "result": "源码结果"},
        {"type": "content", "text": "候选原因"},
    ]
    assert all(check_trace(state, actual, events).values())
    assert not check_trace(state, actual, events + [events[1]])["tool_calls_match_observations_and_events"]
    events[1]["id"] = "wrong"
    assert not check_trace(state, actual, events)["tool_calls_match_observations_and_events"]
