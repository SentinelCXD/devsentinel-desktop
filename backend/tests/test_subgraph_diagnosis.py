import asyncio
from copy import deepcopy
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

pytest.importorskip("langgraph")

from experiments.fixture_tools import FixtureTools, load_fixture
from experiments.subgraph_diagnosis import build_graph
from services.agent import investigator
from services.agent.orchestrator import DiagnosisRuntime

FIXTURE = Path(__file__).parents[1] / "experiments/fixtures/delegated_diagnosis_v1.json"


@pytest.fixture
def wired(monkeypatch, tmp_path):
    monkeypatch.setenv("DEVSENTINEL_DATA_DIR", str(tmp_path))
    fixture = load_fixture(FIXTURE)
    tools, requests = FixtureTools(fixture), []
    monkeypatch.setattr(investigator, "call_tool", tools)
    monkeypatch.setattr(investigator, "tool_schemas", tools.schemas)

    async def create(**kwargs):
        index = len(requests)
        requests.append(deepcopy(kwargs))
        calls, content = None, None
        if index < 2:
            name, args = (("read_log", {"service": "order-service", "max_lines": 20}),
                          ("search_code", {"query": "POOL_MAX"}))[index]
            calls = [SimpleNamespace(id=f"call-{index}", function=SimpleNamespace(name=name, arguments=json.dumps(args)))]
        elif index == 2 and "你是只读调查子 Agent" in kwargs["messages"][0]["content"]:
            ids = [row["content"].splitlines()[0].split(": ", 1)[1] for row in kwargs["messages"] if row["role"] == "tool"]
            content = json.dumps({"status": "candidate", "summary": "池上限偏小，计数略去。", "evidence_ids": ids, "gaps": ["复测"]})
        else:
            content = json.dumps({"root_cause": "pool_limit_too_small", "status": "candidate", "reason": "同运行并发20、池1。",
                                  "quote": "borrowed_total=500 returned_total=500", "gaps": ["单变量复测"]})
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=content, tool_calls=calls), finish_reason="stop")],
            usage=SimpleNamespace(prompt_tokens=80, completion_tokens=20, total_tokens=100))

    runtime = DiagnosisRuntime("graph-test", "graph-run", fixture["question"], create)
    return runtime, requests, tools, fixture


def test_parent_retrieves_omitted_original_and_subgraph_has_private_context(wired):
    runtime, requests, tools, fixture = wired
    initial = {"question": fixture["question"], "parent_private": "parent-only-marker",
               "delegation": {}, "retrieved": [], "answer": ""}
    before = deepcopy(initial)
    updates = []

    async def run():
        async for namespace, update in build_graph(runtime).astream(initial, stream_mode="updates", subgraphs=True):
            updates.append((namespace, update))

    asyncio.run(run())
    assert initial == before
    assert len(tools.body_calls) == 2
    assert any(namespace and "investigate" in update for namespace, update in updates)
    delegation = next(update["delegate"]["delegation"] for ns, update in updates if not ns and "delegate" in update)
    assert "borrowed_total" not in delegation["summary"]
    assert "borrowed_total=500 returned_total=500" in requests[-1]["messages"][-1]["content"]
    assert "parent-only-marker" not in json.dumps(requests[:3], ensure_ascii=False)
    assert runtime.store.usage(runtime.run_id)["total_tokens"] == 400
    assert [row["stage"] for row in runtime.store.usage(runtime.run_id)["calls"]] == ["investigator"] * 3 + ["parent"]


def test_child_cannot_export_a_foreign_or_nonexistent_evidence_id(wired, monkeypatch):
    runtime, requests, _, fixture = wired
    runtime.store.start("another-investigation", "another-run", fixture["question"])
    foreign = runtime.store.capture("another-run", "foreign-call", "read_log", {"service": "order-service"}, "same-service foreign original")
    assert runtime.store.get("another-investigation", foreign["evidence_id"]) is not None
    async def forged(*args):
        return {"status": "candidate", "summary": "同服务但属于其他调查", "evidence_ids": [foreign["evidence_id"]], "gaps": []}
    monkeypatch.setattr("experiments.subgraph_diagnosis.investigate_task", forged)
    with pytest.raises(ValueError, match="没有本次原文"):
        asyncio.run(build_graph(runtime).ainvoke({"question": fixture["question"], "parent_private": "", "delegation": {}, "retrieved": [], "answer": ""}))
    assert requests == []


@pytest.mark.parametrize("engine,expected_calls", [("single", 3), ("subgraph", 4)])
def test_comparison_counts_every_model_request_and_observes_candidate_label(wired, tmp_path, engine, expected_calls):
    from experiments.run_subgraph_compare import run_engine
    runtime, _, _, _ = wired
    original = runtime.create
    # 单Agent在两次取证后直接写报告；子图还需要摘要和父图报告。
    async def create(**kwargs):
        response = await original(**kwargs)
        if engine == "single" and response.choices[0].message.content:
            response.choices[0].message.content = json.dumps({"root_cause": "pool_limit_too_small", "status": "candidate",
                "reason": "池1并发20，借还平衡。", "quote": "borrowed_total=500 returned_total=500", "gaps": ["复测"]})
        return response
    result = asyncio.run(run_engine(engine, create, "scripted-model", tmp_path))
    assert result["error"] is None, result
    assert result["sdk_requests"] == expected_calls
    assert result["total_tokens"] == expected_calls * 100
    assert result["candidate_label_matches"]
    assert result["tool_body_executions"] == 2


@pytest.mark.parametrize("failure", ["invented_quote", "truncated"])
def test_report_failure_preserves_usage_and_fails_comparison(wired, tmp_path, failure):
    from experiments.run_subgraph_compare import run_engine
    runtime, _, _, _ = wired
    original = runtime.create
    async def create(**kwargs):
        response = await original(**kwargs)
        if "original_evidence" in kwargs["messages"][-1]["content"]:
            if failure == "invented_quote":
                data = json.loads(response.choices[0].message.content)
                data["quote"] = "原文中不存在的观测"
                response.choices[0].message.content = json.dumps(data)
            else:
                response.choices[0].finish_reason = "length"
        return response
    result = asyncio.run(run_engine("subgraph", create, "scripted-model", tmp_path))
    assert result["error"] is not None
    assert result["total_tokens"] == 400
