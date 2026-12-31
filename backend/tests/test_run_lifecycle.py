"""第三阶段生命周期契约：状态、事件补取和幂等回放。"""

import asyncio
import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace
from uuid import uuid4

import httpx
import pytest
from fastapi.testclient import TestClient

from server import DiagnosisRequest, app, diagnose_agent, run_manager
from services.agent import loop
from services.agent.storage import connect
from services.agent.run_store import RunManager, RunStore
from services.agent.source_store import sources_for_investigation
from services.mcp import manager as mcp_manager


def _response(text: str):
    return SimpleNamespace(
        choices=[SimpleNamespace(
            message=SimpleNamespace(content=text, tool_calls=None),
            finish_reason="stop",
        )],
        usage=SimpleNamespace(prompt_tokens=10, completion_tokens=5, total_tokens=15),
    )


def _sse(response):
    return [json.loads(line[6:]) for line in response.text.splitlines() if line.startswith("data: ")]


@pytest.fixture
def run(tmp_path, monkeypatch):
    monkeypatch.setenv("DEVSENTINEL_DATA_DIR", str(tmp_path))
    ident = str(uuid4())
    payload = {"messages": [{"role": "user", "content": "查日志",
                             "investigation": {"id": ident, "turn_id": ident}}]}
    return ident, f"/api/agent/investigations/{ident}/runs/{ident}", payload


def _script(monkeypatch, *responses):
    calls = []

    async def create(**kwargs):
        response = responses[len(calls)]
        calls.append(kwargs)
        if isinstance(response, Exception):
            raise response
        return response

    monkeypatch.setattr(loop, "client", SimpleNamespace(
        chat=SimpleNamespace(completions=SimpleNamespace(create=create))))
    monkeypatch.setattr(loop.mcp_manager, "schemas", lambda: [])
    return calls


def _tool_response(*names):
    response = _response("")
    response.choices[0].message.tool_calls = [
        SimpleNamespace(id=f"call-{index}", function=SimpleNamespace(
            name=name, arguments=json.dumps({"title": str(index)})))
        for index, name in enumerate(names)
    ]
    return response


def test_run_manager_persists_events_and_streams_in_order(tmp_path, monkeypatch):
    monkeypatch.setenv("DEVSENTINEL_DATA_DIR", str(tmp_path))
    store, manager = RunStore(), RunManager(RunStore())
    investigation_id, run_id = str(uuid4()), str(uuid4())
    started = store.begin(investigation_id, run_id, "查日志")

    async def factory():
        yield {"type": "step", "name": "round_1", "label": "第 1 轮"}
        yield {"type": "content", "text": "已完成"}

    async def consume():
        manager.start(run_id, factory)
        return [event async for event in manager.stream(run_id, after=started["stream_after"])]

    assert asyncio.run(consume()) == [
        {"type": "step", "name": "round_1", "label": "第 1 轮"},
        {"type": "content", "text": "已完成"},
        {"type": "done"},
    ]
    state = store.state(run_id)
    assert state["status"] == "completed"
    assert state["last_event_seq"] == 3
    assert [row["event"] for row in store.events(run_id, after=1)] == [
        {"type": "content", "text": "已完成"},
        {"type": "done"},
    ]


def test_stop_invalidates_approval_and_is_idempotent(tmp_path, monkeypatch):
    monkeypatch.setenv("DEVSENTINEL_DATA_DIR", str(tmp_path))
    store = RunStore()
    investigation_id, run_id = str(uuid4()), str(uuid4())
    store.begin(investigation_id, run_id, "准备审批")
    assert store.register_approval(run_id, "approval-1")
    assert store.approval_run("approval-1") == run_id

    stopped = store.request_stop(run_id)
    repeated = store.request_stop(run_id)
    assert stopped["status"] == "stopping"
    assert repeated["status"] == "stopping"
    assert store.approval_run("approval-1") is None
    assert store.resolve_approval("approval-1") is False
    store.finish(run_id, "stopped")
    assert store.request_stop(run_id)["status"] == "stopped"


def test_action_receipt_blocks_unknown_replay_and_reuses_completed_result(tmp_path, monkeypatch):
    monkeypatch.setenv("DEVSENTINEL_DATA_DIR", str(tmp_path))
    store = RunStore()
    investigation_id, run_id = str(uuid4()), str(uuid4())
    store.begin(investigation_id, run_id, "执行一次写入")
    args = {"title": "同一动作"}

    claimed = store.claim_action(run_id, "draft_ticket", args)
    assert claimed["state"] == "claimed"
    unknown = store.claim_action(run_id, "draft_ticket", args)
    assert unknown["state"] == "unknown"
    assert "避免重复写入" in unknown["result"]

    store.complete_action(run_id, claimed["action_key"], "[已创建] ticket-1")
    cached = store.claim_action(run_id, "draft_ticket", args)
    assert cached["state"] == "completed"
    assert cached["result"] == "[已创建] ticket-1"


def test_restart_reconciles_activity_and_invalidates_pending_approval(tmp_path, monkeypatch):
    monkeypatch.setenv("DEVSENTINEL_DATA_DIR", str(tmp_path))
    store = RunStore()
    investigation_id, run_id = str(uuid4()), str(uuid4())
    store.begin(investigation_id, run_id, "服务重启前")
    assert store.register_approval(run_id, "approval-restart")
    with connect() as db:
        db.execute("UPDATE agent_run_state SET owner_pid=? WHERE run_id=?", (-1, run_id))

    assert store.reconcile_stale() == 1
    state = store.state(run_id)
    assert state["status"] == "interrupted"
    assert state["error_code"] == "server_restarted"
    assert store.approval_run("approval-restart") is None
    assert store.reconcile_stale() == 0
    tail = store.events(run_id)
    assert tail[-2]["event"]["code"] == "server_restarted"
    assert tail[-1]["event"] == {"type": "done"}
    assert store.begin(investigation_id, run_id, "服务重启前")["stream_after"] == tail[-1]["sequence"]


def test_startup_restores_a_previous_process_without_running_the_model(run, monkeypatch):
    ident, url, payload = run
    calls = _script(monkeypatch, _response("手动重试后完成"))
    # 使用独立进程写入同一个临时数据库，模拟未走 shutdown 就退出的旧服务。
    subprocess.run([sys.executable, "-c", """
import sys
from services.agent.run_store import RunStore
ident = sys.argv[1]
store = RunStore()
store.begin(ident, ident, "查日志")
store.mark_running(ident)
store.append_event(ident, {"type": "step", "name": "old", "label": "旧服务已保存的步骤"})
store.register_approval(ident, "old-approval")
store.mark_awaiting_approval(ident)
""", ident], cwd=Path(__file__).resolve().parents[1], check=True, timeout=30)

    async def no_external_services():
        pass

    monkeypatch.setattr(mcp_manager, "connect_all", no_external_services)
    monkeypatch.setattr(mcp_manager, "close_all", no_external_services)
    with TestClient(app) as client:
        snapshot = client.post(url + "/resume").json()
        assert snapshot["run"]["status"] == "interrupted"
        assert snapshot["events"][0]["event"]["name"] == "old"
        assert snapshot["events"][-2]["event"]["code"] == "server_restarted"
        assert snapshot["events"][-1]["event"] == {"type": "done"}
        assert not calls and RunStore().approval_run("old-approval") is None
        answer = _sse(client.post("/api/agent/diagnose_agent", json=payload))
        assert answer[-2]["text"] == "手动重试后完成"
        assert client.get(url).json()["attempt"] == 2 and len(calls) == 1


def test_stop_wakes_in_memory_approval_future(tmp_path, monkeypatch):
    monkeypatch.setenv("DEVSENTINEL_DATA_DIR", str(tmp_path))
    store = RunStore()
    investigation_id, run_id = str(uuid4()), str(uuid4())
    store.begin(investigation_id, run_id, "审批")

    async def scenario():
        event, future = loop.create_approval(
            "draft_ticket", {"title": "x"}, "write", run_id=run_id
        )
        assert store.request_stop(run_id)["status"] == "stopping"
        loop.invalidate_approvals_for_run(run_id)
        assert await loop.await_approval(future, event["approval_id"]) is False
        assert loop.resolve_approval(event["approval_id"], True) is False

    asyncio.run(scenario())


def test_http_completed_turn_replays_without_another_model_call(tmp_path, monkeypatch):
    monkeypatch.setenv("DEVSENTINEL_DATA_DIR", str(tmp_path))
    requests = []

    async def create(**kwargs):
        requests.append(kwargs)
        return _response("结论保留在服务端")

    monkeypatch.setattr(
        loop,
        "client",
        SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create))),
    )
    ident = str(uuid4())
    payload = {
        "messages": [{"role": "user", "content": "请排查", "investigation": {
            "id": ident, "turn_id": ident,
        }}],
    }
    client = TestClient(app)
    first = client.post("/api/agent/diagnose_agent", json=payload)
    assert first.status_code == 200
    assert _sse(first)[-2:] == [
        {"type": "content", "text": "结论保留在服务端"},
        {"type": "done"},
    ]
    state = client.get(f"/api/agent/investigations/{ident}/runs/{ident}").json()
    assert state["status"] == "completed"
    snapshot = client.get(f"/api/agent/investigations/{ident}/runs/{ident}/events").json()
    assert snapshot["run"]["last_event_seq"] == len(snapshot["events"])

    second = client.post("/api/agent/diagnose_agent", json=payload)
    assert second.status_code == 200
    assert _sse(second)[-2:] == [
        {"type": "content", "text": "结论保留在服务端"},
        {"type": "done"},
    ]
    assert len(requests) == 1


def test_concurrent_retries_claim_one_attempt_and_keep_first_stop_kind(run):
    ident, _, _ = run
    store = RunStore()
    store.begin(ident, ident, "查日志")
    store.request_stop(ident, kind="stopped")
    assert store.request_stop(ident, kind="cancelled")["stop_kind"] == "stopped"
    store.mark_running(ident)
    assert store.state(ident)["status"] == "stopping"
    state = store.finish(ident)
    assert state["status"] == "stopped"
    assert store.finish(ident, "failed") == state
    with ThreadPoolExecutor(max_workers=4) as executor:
        attempts = list(executor.map(lambda _: store.begin(ident, ident, "查日志"), range(4)))
    assert sum(result["start"] for result in attempts) == 1
    assert {result["stream_after"] for result in attempts} == {state["last_event_seq"]}
    assert store.state(ident)["attempt"] == 2


def test_stop_while_queued_writes_a_single_terminal_pair(run):
    ident, _, _ = run
    manager = RunManager()
    manager.store.begin(ident, ident, "查日志")

    async def factory():
        pytest.fail("排队时已停止，不应发起模型请求")
        yield {}

    async def scenario():
        manager.start(ident, factory)
        stopped = await manager.stop(ident)
        assert stopped["status"] == "stopped"
        assert await manager.stop(ident, kind="cancelled") == stopped
        assert ident not in manager._tasks
        return [event async for event in manager.stream(ident)]

    events = asyncio.run(scenario())
    assert [event["type"] for event in events] == ["error", "done"]
    assert events[0]["code"] == "run_stopped" and events[0]["retryable"]


def test_slow_or_disconnected_subscriber_does_not_block_others_or_stop(run):
    ident, _, _ = run
    manager = RunManager()
    manager.store.begin(ident, ident, "查日志")

    async def factory():
        yield {"type": "step", "name": "first", "label": "取证"}
        yield {"type": "content", "text": "保留部分结果"}
        await asyncio.Event().wait()

    async def scenario():
        manager.start(ident, factory)
        slow = manager.stream(ident)
        other = manager.stream(ident)
        assert (await anext(slow))["name"] == "first"
        assert (await anext(other))["name"] == "first"
        assert (await anext(other))["text"] == "保留部分结果"
        await other.aclose()
        assert manager.store.state(ident)["status"] == "running"
        assert (await manager.stop(ident))["status"] == "stopped"
        assert [event["type"] async for event in slow] == ["content", "error", "done"]
        assert not manager._subscribers
        assert not manager._tasks

    asyncio.run(asyncio.wait_for(scenario(), timeout=3))


@pytest.mark.parametrize("action,expected", [("stop", "stopped"), ("cancel", "cancelled")])
def test_http_stop_or_cancel_invalidates_pending_approval_and_scopes_recovery(run, action, expected):
    ident, url, payload = run
    payload["mock_error"] = "approval"

    async def scenario():
        response = await diagnose_agent(DiagnosisRequest(**payload))
        stream = response.body_iterator
        events = [json.loads((await anext(stream))[6:]) for _ in range(3)]
        approval = events[-1]["approval_id"]
        await stream.aclose()
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            current = (await client.get(url)).json()
            assert current["status"] == "awaiting_approval"
            assert current["attempt"] == 1
            foreign = url.replace(ident, str(uuid4()), 1)
            assert (await client.get(foreign)).status_code == 404
            assert (await client.get(foreign + "/events")).status_code == 404
            assert (await client.post(foreign + "/resume")).status_code == 404
            assert (await client.post(foreign + "/" + action)).status_code == 404
            assert (await client.get(url + "/events?after=-1")).status_code == 422
            snapshot = (await client.post(url + "/resume?after=2")).json()
            assert snapshot["run"] == current
            assert [row["event"] for row in snapshot["events"]] == [events[-1]]
            assert (await client.get(url + "/events?after=2")).json() == snapshot
            # 同一轮重复打开也只订阅现有任务。
            reconnected = await diagnose_agent(DiagnosisRequest(**payload, resume_after=2))
            assert json.loads((await anext(reconnected.body_iterator))[6:]) == events[-1]
            state = (await client.post(url + "/" + action)).json()["run"]
            assert state["status"] == expected
            assert state["attempt"] == 1
            assert (await client.post(url + "/stop")).json()["run"] == state
            assert (await client.post(url + "/cancel")).json()["run"] == state
            assert (await client.post("/api/agent/approve", json={
                "approval_id": approval, "approved": True})).status_code == 404
            assert approval not in loop._pending_approvals
            tail = [json.loads(row[6:]) async for row in reconnected.body_iterator]
            assert [row["type"] for row in tail] == ["error", "done"]
            assert tail[0]["code"] == f"run_{expected}"
            assert tail[0]["retryable"] is (action == "stop")
            assert (await client.get(url.rsplit("/", 1)[0])).json() == {"runs": [state]}
            if action == "cancel":
                replay = _sse(await client.post("/api/agent/diagnose_agent", json=payload))
                assert replay[-2:] == tail
                assert not any(e["type"] == "approval_required" for e in replay)
                assert (await client.get(url)).json() == state
            else:
                retry = await diagnose_agent(DiagnosisRequest(**payload))
                retried = [json.loads((await anext(retry.body_iterator))[6:]) for _ in range(3)]
                assert retried[-1]["approval_id"] != approval
                assert (await client.get(url)).json()["attempt"] == 2
                assert (await client.post("/api/agent/approve", json={
                    "approval_id": approval, "approved": True})).status_code == 404
                await run_manager.shutdown()
                assert (await client.get(url)).json()["status"] == "interrupted"
                assert not RunStore().approval_run(retried[-1]["approval_id"])
                await retry.body_iterator.aclose()

    asyncio.run(asyncio.wait_for(scenario(), timeout=4))


def test_failed_turn_resumes_at_saved_tool_boundary_and_replays_only_success(run, monkeypatch):
    ident, url, payload = run
    calls = _script(monkeypatch, _tool_response("read_log"), RuntimeError("中断"), _response("新答案"))
    executions = []
    monkeypatch.setattr(loop, "call_tool", lambda *args: executions.append(args) or "已保存的日志")
    client = TestClient(app)
    endpoint = "/api/agent/diagnose_agent"
    first = _sse(client.post(endpoint, json=payload))
    assert first[-2]["code"] == "llm_call_failed"
    assert _sse(client.post(endpoint, json={**payload, "resume_after": 1})) == first[1:]
    assert client.post(endpoint, json={**payload, "resume_after": 500}).status_code == 409
    assert len(calls) == 2
    second = _sse(client.post(endpoint, json=payload))
    assert second[-2:] == [{"type": "content", "text": "新答案"}, {"type": "done"}]
    assert _sse(client.post(endpoint, json=payload)) == second
    assert len(calls) == 3 and len(executions) == 1
    assert [m["content"] for m in calls[-1]["messages"] if m["role"] == "tool"] == ["已保存的日志"]
    snapshot = client.get(url + "/events").json()
    assert snapshot["run"]["attempt"] == 2
    assert snapshot["run"]["status"] == "completed" and not snapshot["run"]["error_code"]
    assert [row["event"] for row in snapshot["events"]] == first + second
    assert [row["sequence"] for row in snapshot["events"]] == list(range(1, len(first + second) + 1))
    assert RunStore().state(ident)["last_event_seq"] == len(first + second)


def test_replays_and_conflicts_never_bind_new_attachments(run, monkeypatch):
    ident, url, payload = run
    calls = _script(monkeypatch, _response("已读取"))
    endpoint = "/api/agent/diagnose_agent"
    client = TestClient(app)
    sources = [{"name": "orders.log", "content": "first"}]
    failed = _sse(client.post(endpoint, json={**payload, "sources": [{"name": " ", "content": "x"}]}))
    assert failed[0]["code"] == "source_invalid"
    with connect() as db:
        assert db.execute("SELECT count(*) FROM investigation_turns").fetchone()[0] == 0
    first = _sse(client.post(endpoint, json={**payload, "sources": sources}))
    assert first[-2]["text"] == "已读取"
    payload["sources"] = [{"name": "other.log", "content": "new"}]
    assert _sse(client.post(endpoint, json=payload)) == first
    payload["messages"][0]["content"] = "另一个问题"
    assert client.post(endpoint, json=payload).status_code == 409
    assert [item["name"] for item in sources_for_investigation(ident)] == ["orders.log"]
    assert len(calls) == 1 and client.get(url).json()["attempt"] == 2


def test_completed_and_resumed_requests_still_check_the_incident_snapshot(run, monkeypatch):
    ident, url, payload = run
    calls = _script(monkeypatch, _response("生产环境的记录"))
    client = TestClient(app)
    endpoint = "/api/agent/diagnose_agent"
    payload["incident_context"] = {"environment": "production"}
    original = _sse(client.post(endpoint, json=payload))
    state = client.get(url).json()
    payload["incident_context"] = {"environment": "staging"}
    for cursor in (0, 1):
        assert client.post(endpoint, json={**payload, "resume_after": cursor}).status_code == 409
    payload.pop("incident_context")
    assert _sse(client.post(endpoint, json=payload)) == original
    assert client.get(url).json() == state
    assert client.get(url + "/events?after=18446744073709551616").json()["events"] == []
    assert len(calls) == 1 and RunStore().state(ident)["attempt"] == 1


def test_stop_during_batch_preparation_does_not_claim_or_start_tools(run, monkeypatch):
    ident, _, payload = run
    _script(monkeypatch, _tool_response("read_log", "draft_ticket", "draft_ticket"))
    executed = []
    monkeypatch.setattr(loop, "call_tool", lambda *args: executed.append(args) or "[已创建]")

    async def scenario():
        response = await diagnose_agent(DiagnosisRequest(**payload))
        approvals = []
        async for row in response.body_iterator:
            event = json.loads(row[6:])
            if event["type"] == "approval_required":
                approvals.append(event["approval_id"])
                if len(approvals) == 1:
                    assert loop.resolve_approval(approvals[0], True)
                else:
                    await run_manager.stop(ident)
        assert len(approvals) == 2 and not executed
        with connect() as db:
            assert db.execute("SELECT count(*) FROM agent_run_actions").fetchone()[0] == 0

    asyncio.run(asyncio.wait_for(scenario(), timeout=3))


@pytest.mark.parametrize("has_receipt", [False, True])
def test_retried_write_after_interruption_uses_receipt_or_requires_manual_check(run, monkeypatch, has_receipt):
    ident, _, payload = run
    store = RunStore()
    store.begin(ident, ident, "查日志")
    claim = store.claim_action(ident, "draft_ticket", {"title": "0"})
    if has_receipt:
        store.complete_action(ident, claim["action_key"], "[已创建] 原工单")
    store.finish(ident, "interrupted")
    calls = _script(monkeypatch, _tool_response("draft_ticket"), _response("已核对回执"))
    executed = []
    monkeypatch.setattr(loop, "call_tool", lambda *args: executed.append(args) or "[已创建] 重复工单")

    async def scenario():
        response = await diagnose_agent(DiagnosisRequest(**payload))
        events = []
        async for raw in response.body_iterator:
            event = json.loads(raw[6:])
            events.append(event)
            if event["type"] == "approval_required":
                assert loop.resolve_approval(event["approval_id"], True)
        assert sum(event["type"] == "approval_required" for event in events) == 1
        result = next(event["result"] for event in events if event["type"] == "tool_result")
        if has_receipt:
            assert result == "[已创建] 原工单"
        else:
            assert result.startswith("[错误]") and "人工核对目标系统" in result
        assert calls[1]["messages"][-1]["content"] == result
        replay = await diagnose_agent(DiagnosisRequest(**payload))
        assert "approval_required" not in [json.loads(row[6:])["type"] async for row in replay.body_iterator]
        assert not executed and len(calls) == 2

    asyncio.run(asyncio.wait_for(scenario(), timeout=3))


def test_write_success_before_turn_storage_failure_is_not_executed_again(run, monkeypatch):
    from services.agent.investigation import _open_db

    ident, _, payload = run
    _script(monkeypatch, _tool_response("draft_ticket"), _tool_response("draft_ticket"), _response("已恢复"))
    writes = []
    monkeypatch.setattr(loop, "call_tool", lambda *args: writes.append(args) or "[已创建] ticket-1")
    with _open_db() as db:
        db.execute("""CREATE TRIGGER reject_batch BEFORE UPDATE ON investigation_turns
                      BEGIN SELECT RAISE(ABORT, 'failed after write'); END""")

    async def attempt():
        response = await diagnose_agent(DiagnosisRequest(**payload))
        events = []
        async for raw in response.body_iterator:
            event = json.loads(raw[6:])
            events.append(event)
            if event["type"] == "approval_required":
                assert loop.resolve_approval(event["approval_id"], True)
        return events

    async def scenario():
        first = await attempt()
        assert first[-2]["code"] == "investigation_storage" and len(writes) == 1
        with _open_db() as db:
            db.execute("DROP TRIGGER reject_batch")
        second = await attempt()
        assert second[-2]["text"] == "已恢复"
        assert [row["result"] for row in second if row["type"] == "tool_result"] == ["[已创建] ticket-1"]
        assert len(writes) == 1 and RunStore().state(ident)["attempt"] == 2

    asyncio.run(asyncio.wait_for(scenario(), timeout=3))


def test_stopping_inflight_collaborative_request_does_not_reset_unknown_usage(run, monkeypatch):
    from services.agent.evidence_store import EvidenceStore

    ident, _, payload = run
    payload["collaboration"] = True
    entered = asyncio.Event()
    calls = []

    async def create(**kwargs):
        calls.append(kwargs)
        if len(calls) == 1:
            entered.set()
            await asyncio.Event().wait()
        return _response("新轮继续调查")

    monkeypatch.setattr(loop, "client", SimpleNamespace(
        chat=SimpleNamespace(completions=SimpleNamespace(create=create))))

    async def scenario():
        response = await diagnose_agent(DiagnosisRequest(**payload))
        await entered.wait()
        state = await run_manager.stop(ident)
        assert state["status"] == "stopped"
        events = [json.loads(row[6:]) async for row in response.body_iterator]
        assert events[-2]["code"] == "run_stopped"
        assert EvidenceStore().usage(ident)["total_tokens"] is None
        retry = await diagnose_agent(DiagnosisRequest(**payload))
        events = [json.loads(row[6:]) async for row in retry.body_iterator]
        assert any("用量未知" in row.get("message", "") for row in events)
        assert len(calls) == 1 and RunStore().state(ident)["status"] == "failed"
        payload["messages"][0]["investigation"]["turn_id"] = str(uuid4())
        payload["messages"][0]["content"] = "补查"
        followup = await diagnose_agent(DiagnosisRequest(**payload))
        events = [json.loads(row[6:]) async for row in followup.body_iterator]
        assert any(row.get("text") == "新轮继续调查" for row in events)
        assert len(calls) == 2 and EvidenceStore().usage(ident)["total_tokens"] is None

    asyncio.run(asyncio.wait_for(scenario(), timeout=3))


def test_approval_timeout_survives_replay_and_cannot_be_approved_late(run, monkeypatch):
    ident, url, payload = run
    monkeypatch.setattr(loop, "APPROVAL_TIMEOUT", 0.02)
    payload["mock_error"] = "approval"
    client = TestClient(app)
    endpoint = "/api/agent/diagnose_agent"
    events = _sse(client.post(endpoint, json=payload))
    approval = next(row["approval_id"] for row in events if row["type"] == "approval_required")
    assert any(row.get("result", "").startswith("[错误]") for row in events)
    assert client.get(url).json()["status"] == "completed"
    with connect() as db:
        assert db.execute("SELECT state FROM agent_run_approvals WHERE approval_id=? AND run_id=?",
                          (approval, ident)).fetchone()[0] == "expired"
    assert client.post("/api/agent/approve", json={"approval_id": approval, "approved": True}).status_code == 404
    assert not any(e["type"] == "approval_required" for e in _sse(client.post(endpoint, json=payload)))


@pytest.mark.parametrize("with_error,expected", [(False, "limited"), (True, "failed")])
def test_budget_summary_and_unknown_usage_have_distinct_server_outcomes(run, with_error, expected):
    ident, _, _ = run
    manager = RunManager()
    manager.store.begin(ident, ident, "查日志")

    async def factory():
        yield {"type": "step_result", "name": "budget_summary", "data": {}}
        if with_error:
            yield {"type": "error", "code": "diagnosis_budget_stopped",
                   "message": "先前请求用量未知", "retryable": False}
        else:
            yield {"type": "content", "text": "阶段性报告"}

    async def scenario():
        manager.start(ident, factory)
        assert [event async for event in manager.stream(ident)][-1] == {"type": "done"}
        assert manager.store.state(ident)["status"] == expected
        if not with_error:
            assert not manager.store.begin(ident, ident, "查日志")["start"]

    asyncio.run(scenario())
