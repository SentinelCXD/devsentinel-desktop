"""预算统计覆盖重试、收尾与未知用量，不能把未记录请求算成免费。"""

import asyncio
import json
from types import SimpleNamespace

import pytest

from experiments.token_meter import TokenBudgetReached, TokenMeter, UsageUnavailable


def response(content="回答", total=10, tool_calls=None):
    return SimpleNamespace(
        usage=SimpleNamespace(prompt_tokens=total - 2, completion_tokens=2, total_tokens=total),
        choices=[SimpleNamespace(message=SimpleNamespace(content=content, tool_calls=tool_calls))],
    )


def test_soft_budget_records_crossing_response_then_blocks_next_call():
    requests = []

    async def create(**kwargs):
        requests.append(kwargs)
        return response(total=60)

    async def exercise():
        meter = TokenMeter(create, budget=100)
        await meter(messages=[])
        await meter(messages=[])
        with pytest.raises(TokenBudgetReached):
            await meter(messages=[])
        assert len(requests) == 2
        assert meter.summary()["total_tokens"] == 120
        assert meter.summary()["overshoot_tokens"] == 20

    asyncio.run(exercise())


@pytest.mark.parametrize("failure", ["missing_usage", "request_error", "cancelled"])
def test_unknown_usage_stops_further_requests_and_does_not_claim_zero_cost(failure):
    async def create(**kwargs):
        if failure == "request_error":
            raise ConnectionError("模拟响应丢失")
        if failure == "cancelled":
            raise asyncio.CancelledError()
        result = response()
        result.usage = None
        return result

    async def exercise():
        meter = TokenMeter(create, budget=100)
        exception = {"missing_usage": UsageUnavailable, "request_error": ConnectionError,
                     "cancelled": asyncio.CancelledError}[failure]
        with pytest.raises(exception):
            await meter(messages=[])
        with pytest.raises(UsageUnavailable):
            await meter(messages=[])
        assert len(meter.calls) == 1
        assert meter.summary()["total_tokens"] is None
        assert not meter.summary()["usage_complete"]

    asyncio.run(exercise())


def test_exact_budget_blocks_next_request_and_applies_shared_model_settings():
    async def create(**kwargs):
        assert kwargs["temperature"] == 0
        assert kwargs["max_tokens"] == 12
        return response(total=10)

    async def exercise():
        meter = TokenMeter(create, budget=10, max_output_tokens=12)
        await meter(messages=[], temperature=0.9, max_tokens=999)
        with pytest.raises(TokenBudgetReached):
            await meter(messages=[])
        assert meter.summary()["overshoot_tokens"] == 0

    asyncio.run(exercise())


def test_graph_counts_invalid_json_retry_assessments_and_final_report():
    pytest.importorskip("langgraph")
    pytest.importorskip("jsonschema")
    from experiments.fixture_tools import load_fixture
    from experiments.run_token_compare import run_engine

    script = [
        "invalid JSON",
        json.dumps({"reason": "核对资料", "plan": [
            {"goal": "日志", "tool": "read_log", "args": {"service": "order-service", "max_lines": 20}},
            {"goal": "源码", "tool": "search_code", "args": {"query": "POOL_MAX"}},
        ]}),
        json.dumps({"sufficient": False, "need_replan": False, "can_investigate": True,
                    "gaps": ["源码和运行版本"], "reason": "继续执行计划"}),
        json.dumps({"sufficient": False, "need_replan": False, "can_investigate": False,
                    "gaps": ["运行版本"], "reason": "保留缺口"}),
        json.dumps({"facts": [{"text": "合成日志记录超时", "evidence_ids": ["E1"]}],
                    "mechanisms": [], "unconfirmed": ["运行版本"], "suggested_validation": ["核对部署"]}),
    ]

    async def create(**kwargs):
        return response(content=script.pop(0))

    result = asyncio.run(run_engine("graph", load_fixture(), create, "fake-model", 1000, 800, 10))
    assert not script
    assert result["summary"]["total_tokens"] == 50
    assert result["summary"]["sdk_requests"] == 5
    assert result["summary"]["tool_body_executions"] == 2
    assert result["summary"]["has_content"]
    assert result["summary"]["tool_pairs_valid"]
    assert result["summary"]["last_decision_has_all_results"]
    assert [row["stage"] for row in result["sdk_calls"]] == ["planner", "planner", "review", "review", "report"]
    assert sum((call.get("usage") or {}).get("total_tokens", 0) for call in result["strategy_calls"]) == 40


def test_handwritten_budget_exhaustion_cannot_make_free_followup_call():
    pytest.importorskip("langgraph")
    pytest.importorskip("jsonschema")
    from experiments.fixture_tools import load_fixture
    from experiments.run_token_compare import run_engine

    async def create(**kwargs):
        call = SimpleNamespace(id="a", function=SimpleNamespace(name="read_log", arguments=json.dumps(
            {"service": "order-service", "max_lines": 20})))
        return response(content="", total=10, tool_calls=[call])

    result = asyncio.run(run_engine("handwritten", load_fixture(), create, "fake-model", 10, 800, 10))
    assert result["summary"]["sdk_requests"] == 1
    assert result["summary"]["total_tokens"] == 10
    assert result["summary"]["tool_body_executions"] == 1
    assert not result["summary"]["has_content"]
    assert result["summary"]["event_errors"] == ["llm_call_failed"]
    assert not result["summary"]["last_decision_has_all_results"]


@pytest.mark.parametrize("finish_reason,expected", [("stop", True), ("length", False)])
def test_live_run_exit_status_rejects_truncated_content(finish_reason, expected):
    pytest.importorskip("langgraph")
    pytest.importorskip("jsonschema")
    from experiments.fixture_tools import load_fixture
    from experiments.run_token_compare import run_engine, run_is_complete

    async def create(**kwargs):
        result = response(content="已有文本仍可能被截断")
        result.model_dump = lambda **options: {"choices": [{"finish_reason": finish_reason}]}
        return result

    run = asyncio.run(run_engine("handwritten", load_fixture(), create, "fake-model", 100, 800, 10))
    assert run["summary"]["has_content"]
    assert run_is_complete(run["summary"]) is expected
