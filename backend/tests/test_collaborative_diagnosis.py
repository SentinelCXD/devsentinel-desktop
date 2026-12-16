import asyncio
from copy import deepcopy
import json
from types import SimpleNamespace

import pytest

from services.agent import investigator, loop
from services.agent.orchestrator import DiagnosisRuntime, RuntimeStopped


def response(content=None, calls=None, tokens=100):
    return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=content, tool_calls=calls))],
                           usage=SimpleNamespace(prompt_tokens=tokens-20, completion_tokens=20, total_tokens=tokens))


def call(name, args, ident="call-1"):
    return SimpleNamespace(id=ident, function=SimpleNamespace(name=name, arguments=json.dumps(args)))


@pytest.fixture
def wired(monkeypatch, tmp_path):
    monkeypatch.setenv("DEVSENTINEL_DATA_DIR", str(tmp_path))
    requests, executions, script = [], [], []

    async def create(**kwargs):
        requests.append(deepcopy(kwargs))
        item = script.pop(0)
        if callable(item):
            return item(kwargs)
        if isinstance(item, Exception):
            raise item
        return item

    def dispatch(name, args):
        executions.append((name, args))
        return "run=B pool=1 borrowed_total=500 returned_total=500 active_after_idle_60s=0"

    monkeypatch.setattr(investigator, "call_tool", dispatch)
    runtime = DiagnosisRuntime("A", "run-A", "orders 504", create)
    return runtime, requests, executions, script


def finish_child(kwargs):
    text = next(m["content"] for m in kwargs["messages"] if m["role"] == "tool")
    evidence_id = text.splitlines()[0].split(": ", 1)[1]
    return response(json.dumps({"status": "candidate", "summary": "池上限过小是候选，需复测",
                                "evidence_ids": [evidence_id], "gaps": ["同负载复测"]}, ensure_ascii=False))


def test_parent_delegates_private_child_retrieves_omitted_evidence_and_counts_all_calls(wired):
    runtime, requests, executions, script = wired

    def lookup(kwargs):
        delegated = json.loads(next(m["content"] for m in kwargs["messages"] if m["role"] == "tool"))
        return response(calls=[call("get_evidence", {"evidence_id": delegated["evidence_ids"][0]}, "lookup")])

    script.extend([
        response(calls=[call("delegate_investigation", {"goal": "核对 orders 生效配置与连接借还"})]),
        response(calls=[call("read_log", {"service": "orders"})]), finish_child,
        lookup, response("本次借还500/500，池上限过小为候选，缺复测。"),
    ])

    async def run():
        return [e async for e in loop.agent_loop("orders 504", history=[{"role": "user", "content": "parent-private-marker"}], runtime=runtime)]

    events = asyncio.run(run())
    assert events[-1]["type"] == "content"
    assert len(executions) == 1
    assert "parent-private-marker" not in json.dumps(requests[1], ensure_ascii=False)
    assert {s["function"]["name"] for s in requests[1]["tools"]} <= investigator.READ_TOOLS
    assert "borrowed_total=500 returned_total=500" in next(m["content"] for m in requests[-1]["messages"] if m.get("tool_call_id") == "lookup")
    assert runtime.store.usage("run-A")["total_tokens"] == 500
    calls = [e["id"] for e in events if e["type"] == "tool_call"]
    assert calls == [e["id"] for e in events if e["type"] == "tool_result"]


def test_child_cannot_write_even_when_model_emits_write_call(wired):
    runtime, requests, executions, script = wired
    script.extend([response(calls=[call("draft_ticket", {"title": "不允许"})]),
                   response(json.dumps({"status": "insufficient", "summary": "无现场证据", "evidence_ids": [], "gaps": ["需日志"]}))])
    result = asyncio.run(runtime.call("delegate_investigation", {"goal": "检查日志"}))
    assert json.loads(result)["status"] == "insufficient"
    assert executions == []
    assert "不能写入" in requests[1]["messages"][-1]["content"]


def test_finished_child_is_reused_by_new_runtime_after_parent_retry(wired):
    runtime, requests, executions, script = wired
    script.extend([response(calls=[call("read_log", {})]), finish_child])
    args = {"goal": "核对借还"}
    first = json.loads(asyncio.run(runtime.call("delegate_investigation", args)))
    resumed = DiagnosisRuntime("A", "run-A", "orders 504", runtime.create)
    second = json.loads(asyncio.run(resumed.call("delegate_investigation", args)))
    assert first["evidence_ids"] == second["evidence_ids"] and second["reused"]
    assert len(requests) == 2 and len(executions) == 1


def test_shared_soft_budget_and_missing_usage_stop_next_request(wired):
    runtime, requests, _, script = wired
    runtime.budget = 90
    script.append(response("answer"))

    async def run():
        await runtime.request("parent", messages=[])
        with pytest.raises(RuntimeStopped, match="共享"):
            await runtime.request("investigator", messages=[])

    asyncio.run(run())
    assert len(requests) == 1
    runtime.store.start("B", "run-B", "unknown")
    unknown = DiagnosisRuntime("B", "run-B", "unknown", runtime.create)
    bad = response("answer")
    bad.usage = None
    script.append(bad)

    async def run_unknown():
        with pytest.raises(RuntimeStopped, match="有效用量"):
            await unknown.request("parent")
        with pytest.raises(RuntimeStopped, match="未知"):
            await unknown.request("parent")

    asyncio.run(run_unknown())
    assert unknown.store.usage("run-B")["total_tokens"] is None


def test_missing_or_foreign_evidence_never_leaks_to_parent(wired):
    runtime, _, _, _ = wired
    runtime.store.start("B", "run-B", "other")
    row = runtime.store.capture("run-B", "t", "read_log", {}, "foreign-private-marker")
    output = asyncio.run(runtime.call("get_evidence", {"evidence_id": row["evidence_id"]}))
    assert output.startswith("[错误]") and "foreign-private-marker" not in output


def test_child_timeout_records_unknown_usage_and_stops_next_model_request(wired, monkeypatch):
    runtime, _, _, _ = wired

    async def delayed(**kwargs):
        await asyncio.sleep(1)

    runtime.create = delayed
    monkeypatch.setattr(investigator, "TIMEOUT_SECONDS", 0.01)
    output = asyncio.run(runtime.call("delegate_investigation", {"goal": "核对日志"}))
    assert output.startswith("[错误]") and "TimeoutError" in output
    assert runtime.store.usage("run-A")["total_tokens"] is None
    assert runtime.store.usage("run-A")["sdk_requests"] == 1


def test_parent_cannot_finalize_an_unknown_current_evidence_id(wired):
    runtime, requests, _, script = wired
    script.extend([response("根据 E-nonexistent 已确认根因"), response("根据 E-still-missing 已确认根因")])

    async def run():
        return [event async for event in loop.agent_loop("orders 504", runtime=runtime)]

    events = asyncio.run(run())
    assert len(requests) == 2
    assert events[-1]["text"].startswith("[证据不足]")


def test_history_refreshes_effective_revision_and_removes_withdrawn_case(wired):
    runtime, _, _, _ = wired
    runtime.store.start("B", "run-B", "orders 504")
    row = runtime.store.capture("run-B", "t", "read_log", {}, "pool=1; controlled retest")
    payload = {"service": "orders", "symptom": "504", "root_cause": "历史根因一",
               "applicability": "核对现场", "confirmed_by": "测试署名", "reason": "确认", "evidence": [row]}
    saved = runtime.memory.save("B", payload, 0)
    assert "历史根因一" in runtime.context()
    runtime.memory.save("B", {**payload, "root_cause": "历史根因二", "reason": "更正"}, 1)
    assert "历史根因二" in runtime.context() and "历史根因一" not in runtime.context()
    runtime.memory.retract(saved["case_id"], 2, "测试署名", "撤回")
    assert "历史根因二" not in runtime.context()


def test_reused_provider_call_id_keeps_distinct_parent_evidence(wired, monkeypatch):
    runtime, requests, _, script = wired
    monkeypatch.setattr(loop, "call_tool", lambda name, args: name + " actual observation")
    script.extend([response(calls=[call("read_log", {})]),
                   response(calls=[call("search_code", {"query": "POOL_MAX"})]), response("仍需现场复测")])

    async def run():
        return [event async for event in loop.agent_loop("orders 504", runtime=runtime)]

    assert asyncio.run(run())[-1]["type"] == "content"
    rows = runtime.store.evidence("A")
    assert len(rows) == 2 and len({row["tool_call_id"] for row in rows}) == 2
    tool_ids = [row["tool_call_id"] for row in requests[-1]["messages"] if row["role"] == "tool"]
    assert len(set(tool_ids)) == 2


def test_request_is_durably_pending_before_model_boundary(wired):
    runtime, _, _, _ = wired

    async def create(**kwargs):
        fresh = DiagnosisRuntime("A", "run-A", "orders 504", runtime.create)
        pending = fresh.store.usage("run-A")
        assert pending["sdk_requests"] == 1 and pending["total_tokens"] is None
        assert pending["calls"][0]["error"] == "pending"
        return response("answer")

    runtime.create = create
    asyncio.run(runtime.request("parent"))
    usage = runtime.store.usage("run-A")
    assert usage["total_tokens"] == 100 and usage["sdk_requests"] == 1


def test_recorded_large_parent_inputs_finish_with_report_before_budget_exhaustion(wired, monkeypatch):
    """回放五次请求用量，要求为报告预留预算，不能只留下停止错误。"""
    runtime, requests, _, _ = wired
    recorded = [(6606, 116), (6965, 91), (7581, 102), (8251, 110), (9217, 99)]
    normal_calls = []

    async def replay(**kwargs):
        requests.append(deepcopy(kwargs))
        if not kwargs.get("tools"):
            return response("阶段性报告：已见池上限为1，借还平衡；根因尚需同负载复测。", tokens=1600)
        index = len(normal_calls)
        normal_calls.append(index)
        prompt, completion = recorded[index]
        result = response(calls=[call("read_log", {"keywords": [f"probe-{index}"]}, f"read-{index}")], tokens=prompt+completion)
        result.usage.prompt_tokens, result.usage.completion_tokens = prompt, completion
        return result

    runtime.create = replay
    monkeypatch.setattr(loop, "call_tool", lambda name, args: "pool=1 borrowed_total=500 returned_total=500")

    async def run():
        return [event async for event in loop.agent_loop("orders 504", runtime=runtime)]

    events = asyncio.run(run())
    assert any(event["type"] == "content" for event in events), (
        f"缺少报告：普通调用{len(normal_calls)}次，用量{runtime.store.usage('run-A')['known_total_tokens']}，末事件{events[-1]}"
    )
    assert not any(event.get("code") == "diagnosis_budget_stopped" for event in events)
    assert len(normal_calls) == 3 and len(requests) == 4
    assert not requests[-1].get("tools")
    assert runtime.store.usage("run-A")["known_total_tokens"] <= runtime.budget


def test_already_exhausted_run_returns_saved_evidence_report_without_new_model_call(wired):
    runtime, requests, _, _ = wired
    evidence = runtime.observe("saved-tool", "read_log", {}, "borrowed_total=500 returned_total=500")
    runtime.store.record_usage("run-A", "old-call", "parent", {"total_tokens": 39138}, 1.0)

    async def run():
        return [event async for event in loop.agent_loop("orders 504", runtime=runtime)]

    events = asyncio.run(run())
    reports = [event["text"] for event in events if event["type"] == "content"]
    assert reports, "已耗尽运行应展示已有证据，不能再次请求模型或只显示预算错误"
    assert evidence["evidence_id"] in reports[0] and "borrowed_total=500" in reports[0]
    assert "39138" in reports[0] and "尚未确认" in reports[0]
    assert requests == [] and runtime.store.usage("run-A")["known_total_tokens"] == 39138


def test_child_preserves_report_reserve_and_parent_can_finish(wired):
    runtime, requests, _, script = wired
    runtime.store.record_usage("run-A", "parent-before", "parent",
                               {"prompt_tokens": 6606, "completion_tokens": 116, "total_tokens": 6722}, 0.1)
    runtime.store.record_usage("run-A", "child-before", "investigator",
                               {"prompt_tokens": 10000, "completion_tokens": 1000, "total_tokens": 11000}, 0.1)
    result = asyncio.run(runtime.call("delegate_investigation", {"goal": "继续调查"}))
    assert "预留报告额度" in result and requests == []
    script.append(response("阶段性报告：现场资料仍有缺口，根因尚未确认。", tokens=1000))

    async def run():
        return [event async for event in loop.agent_loop("orders 504", runtime=runtime)]

    events = asyncio.run(run())
    assert events[-1]["type"] == "content" and not requests[0].get("tools")
    assert runtime.store.usage("run-A")["known_total_tokens"] == 18722


def test_budget_summary_cannot_execute_tools_or_claim_its_side_effects(wired, monkeypatch):
    runtime, requests, _, script = wired
    runtime.observe("saved", "read_log", {}, "pool=1 borrowed_total=500 returned_total=500")
    runtime.store.record_usage("run-A", "prior", "parent",
                               {"prompt_tokens": 7581, "completion_tokens": 13880, "total_tokens": 21461}, 0.1)
    executed = []
    monkeypatch.setattr(loop, "call_tool", lambda name, args: executed.append(name))
    script.append(response("已修复并已归档", calls=[call("draft_ticket", {})]))

    async def run():
        return [event async for event in loop.agent_loop("orders 504", runtime=runtime)]

    events = asyncio.run(run())
    assert executed == [] and len(requests) == 1 and not requests[0].get("tools")
    assert events[-1]["type"] == "content" and "尚未确认" in events[-1]["text"]
    assert "已修复并已归档" not in events[-1]["text"]
    assert not any(event["type"] in {"tool_call", "approval_required"} for event in events)
