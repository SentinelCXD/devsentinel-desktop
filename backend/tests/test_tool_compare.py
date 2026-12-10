"""真实循环和真实图都须暴露校验失败，且审计能发现丢失或错配结果。"""

import asyncio
from copy import deepcopy

import pytest

pytest.importorskip("langgraph")
pytest.importorskip("jsonschema")

from experiments.fixture_tools import FixtureTools, load_fixture
from experiments.run_tool_compare import audit, run_graph, run_handwritten
from experiments.trace_audit import check_tool_pairs


def test_pair_audit_accepts_out_of_order_error_results_but_rejects_duplicates():
    events = [
        {"type": "tool_call", "id": "a", "name": "read_log"},
        {"type": "tool_call", "id": "b", "name": "read_log"},
        {"type": "tool_result", "id": "b", "name": "read_log", "result": "日志"},
        {"type": "tool_result", "id": "a", "name": "read_log", "result": "[错误] 参数非法"},
    ]
    assert check_tool_pairs(events)
    assert not check_tool_pairs(events + [events[-1]])
    assert not check_tool_pairs(events + [events[0]])
    assert not check_tool_pairs(events[:-1])
    assert check_tool_pairs([])


@pytest.mark.parametrize("runner", [run_handwritten, run_graph])
@pytest.mark.parametrize("case_name", ["success", "invalid_then_repair"])
def test_existing_engine_returns_every_result_and_preserves_user_question(runner, case_name):
    fixture = load_fixture()
    case = next(c for c in fixture["cases"] if c["name"] == case_name)
    result = asyncio.run(runner(fixture, case))
    assert all(audit(result, fixture, case).values())
    assert len(result["body_calls"]) == 2
    assert sum(not a["body_executed"] for a in result["attempts"]) == (case_name == "invalid_then_repair")


@pytest.mark.parametrize("runner", [run_handwritten, run_graph])
def test_audit_rejects_wrong_result_id_and_missing_error_in_next_input(runner):
    fixture = load_fixture()
    case = next(c for c in fixture["cases"] if c["name"] == "invalid_then_repair")
    original = asyncio.run(runner(fixture, case))
    wrong_id = deepcopy(original)
    next(e for e in wrong_id["events"] if e["type"] == "tool_result")["id"] = "wrong"
    assert not audit(wrong_id, fixture, case)["calls_results_arguments_and_ids_match"]

    missing_error = deepcopy(original)
    if missing_error["engine"] == "handwritten":
        entry = missing_error["inputs"][1]
        entry["payload"]["messages"] = [m for m in entry["payload"]["messages"] if m["role"] != "tool"]
    else:
        entry = next(e for e in missing_error["inputs"] if e["stage"] == "assessor")
        entry["payload"]["state"]["evidence"] = []
    assert not audit(missing_error, fixture, case)["all_prior_results_reach_next_decision"]


@pytest.mark.parametrize("runner", [run_handwritten, run_graph])
@pytest.mark.parametrize("mutation", ["changed_content", "duplicate", "extra"])
def test_audit_detects_corrupted_context_while_events_remain_correct(runner, mutation):
    fixture = load_fixture()
    case = next(c for c in fixture["cases"] if c["name"] == "invalid_then_repair")
    run = asyncio.run(runner(fixture, case))
    if run["engine"] == "handwritten":
        entries = run["inputs"][1]["payload"]["messages"]
        original = next(m for m in entries if m["role"] == "tool")
        id_field, content_field = "tool_call_id", "content"
    else:
        entry = next(e for e in run["inputs"] if e["stage"] == "assessor")
        entries = entry["payload"]["state"]["evidence"]
        original = entries[0]
        id_field, content_field = "tool_call_id", "observation"
    if mutation == "changed_content":
        original[content_field] = "没有实际返回的日志"
    else:
        extra = deepcopy(original)
        if mutation == "extra":
            extra[id_field] = "invented_id"
        entries.append(extra)
    checks = audit(run, fixture, case)
    assert checks["tool_calls_have_unique_matching_results"]
    assert not checks["all_prior_results_reach_next_decision"]


def test_fixture_dispatch_does_not_execute_unknown_tool_or_invalid_arguments():
    fixture = load_fixture()
    tools = FixtureTools(fixture)
    assert tools("unknown", {}).startswith("[错误]")
    assert tools("read_log", {"service": "order-service", "max_lines": 0}).startswith("[错误]")
    assert tools("read_log", {"service": "order-service", "max_lines": "20"}).startswith("[错误]")
    assert tools.body_calls == []
    assert all(not attempt["body_executed"] for attempt in tools.attempts)


def test_fixture_success_keeps_exact_evidence_and_errors_keep_prefix():
    fixture = load_fixture()
    tools = FixtureTools(fixture)
    for request in fixture["cases"][1]["requests"]:
        result = tools(request["name"], request["args"])
        if request["expected_valid"]:
            assert result == next(t["fixed_result"] for t in fixture["tools"] if t["name"] == request["name"])
        else:
            assert result == request["expected_error"]
