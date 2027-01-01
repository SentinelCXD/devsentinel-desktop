"""用合成标记检查现有调查的数据去向；只在内存中接收 SDK 序列化后的 HTTP 请求。"""

import asyncio
from functools import partial
import json
import logging
import re
from uuid import uuid4

from fastapi.testclient import TestClient
import httpx
from openai import AsyncOpenAI
import pytest

from server import app
from services.agent import investigator, loop, reporter
from services.agent.evidence_store import EvidenceStore
from services.agent.orchestrator import runtime_for
from services.agent.source_store import register_sources
from services.llm import client as llm_client


MODEL = llm_client.ProviderConfig("test", "https://model.invalid/v1", "synthetic-auth-marker", "offline-test")
AGENT = "/api/agent/diagnose_agent"


def completion(text=None, *, calls=None):
    message = {"role": "assistant", "content": text}
    if calls:
        message["tool_calls"] = calls
    return httpx.Response(200, json={
        "id": "test", "object": "chat.completion", "created": 1, "model": MODEL.model,
        "choices": [{"index": 0, "message": message, "finish_reason": "tool_calls" if calls else "stop"}],
        "usage": {"prompt_tokens": 80, "completion_tokens": 20, "total_tokens": 100},
    })


@pytest.fixture
def api(monkeypatch, tmp_path, caplog):
    """保留真实工具、SSE 和临时 SQLite；避免启动外部 MCP 或访问模型服务。"""
    monkeypatch.setenv("DEVSENTINEL_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(loop.mcp_manager, "schemas", lambda: [])
    caplog.set_level(logging.INFO)
    requests, script = [], []

    def receive(request):
        requests.append(request)
        if not script:
            pytest.fail("意外的额外模型请求")
        reply = script.pop(0)
        return reply(json.loads(request.content)) if callable(reply) else reply

    http = httpx.AsyncClient(transport=httpx.MockTransport(receive), trust_env=False)
    monkeypatch.setattr(llm_client, "AsyncOpenAI", partial(AsyncOpenAI, http_client=http))
    monkeypatch.setattr(llm_client.config, "LLM_MAX_RETRIES", 2)
    sdk = llm_client.create_client(MODEL)
    monkeypatch.setattr(loop, "client", sdk)
    for module in (llm_client, loop, investigator, reporter):
        monkeypatch.setattr(module, "provider", MODEL)
    # TestClient 的上下文管理器会执行应用 lifespan，进而启动真实的 MCP 子进程。
    client = TestClient(app)
    try:
        yield client, script, requests
    finally:
        client.close()
        asyncio.run(sdk.close())

    for request in requests:
        assert request.url == f"{MODEL.base_url}/chat/completions"
        assert json.loads(request.content)["model"] == MODEL.model
        assert request.headers["authorization"] == f"Bearer {MODEL.api_key}"
        assert MODEL.api_key.encode() not in request.content
        assert all(MODEL.api_key not in value for key, value in request.headers.items() if key != "authorization")
    for record in caplog.get_records("call"):
        assert MODEL.api_key not in record.getMessage()
        assert "UNREAD_LINE" not in record.getMessage()
    for file in tmp_path.glob("investigations.sqlite3*"):
        assert MODEL.api_key.encode() not in file.read_bytes()


def ask(ident, question, *, turn=None, **options):
    metadata = {"id": ident, "turn_id": turn or ident}
    return {"messages": [{"role": "user", "content": question, "investigation": metadata}], **options}


def read_selected_line(body):
    source_id, = re.findall(r"S-[0-9a-f]{32}", body["messages"][0]["content"])
    args = json.dumps({"source_id": source_id, "request_id": "req-selected"})
    function = {"name": "read_authorized_log", "arguments": args}
    return completion(calls=[{"id": "read", "type": "function", "function": function}])


@pytest.mark.parametrize("collaboration", [False, True])
def test_only_matching_log_lines_reach_model_and_replay(api, collaboration):
    client, script, requests = api
    ident = str(uuid4())
    path = f"/api/agent/investigations/{ident}"
    selected = "2026-12-16T04:00:00Z request_id=req-selected message="
    other = register_sources(str(uuid4()), [{"name": "same.log", "content": selected + "FOREIGN_LOG"}])[0]
    log = selected + "HIT_LINE\n2026-12-16T04:01:00Z request_id=req-other message=UNREAD_LINE\n"
    first = ask(ident, "定位请求", collaboration=collaboration, sources=[{"name": "same.log", "content": log}])
    script.extend([read_selected_line, completion("已检查。"), completion("待复测。")])
    initial = client.post(AGENT, json=first)
    assert initial.status_code == 200 and "已检查。" in initial.text
    assert len(requests) == 2
    assert b"HIT_LINE" not in requests[0].content
    assert b"HIT_LINE" in requests[1].content

    snapshots = [client.get(path + "/knowledge"), client.get(path + "/rca"),
                 client.get(f"{path}/runs/{ident}/events"), client.post(f"{path}/runs/{ident}/resume"),
                 client.post(AGENT, json=first)]
    assert all(response.status_code == 200 for response in snapshots)
    assert len(requests) == 2
    knowledge = snapshots[0].json()
    assert "content" not in knowledge["sources"][0]
    assert "HIT_LINE" in knowledge["evidence"][0]["observation"]
    assert "HIT_LINE" in snapshots[-1].text

    followup = client.post(AGENT, json=ask(ident, "还有什么缺口？", turn=str(uuid4()), collaboration=collaboration))
    assert followup.status_code == 200 and "待复测。" in followup.text
    assert len(requests) == 3
    for message in [*requests, initial, *snapshots, followup]:
        for marker in ("FOREIGN_LOG", other["source_id"], "UNREAD_LINE", MODEL.api_key):
            assert marker.encode() not in message.content


def test_child_receives_only_delegated_evidence_and_goal(api):
    _, script, requests = api
    runtime = runtime_for("local", "parent", "PRIVATE_PARENT_QUESTION")
    chosen = runtime.observe("first", "read_log", {}, "DELEGATED_LINE")
    runtime.observe("second", "read_log", {}, "PARENT_ONLY_LINE")
    task = {"goal": "CHECK_TIMEOUT", "evidence_ids": [chosen["evidence_id"]]}
    script.append(completion(json.dumps({
        "status": "insufficient", "summary": "待复测", "evidence_ids": task["evidence_ids"], "gaps": [],
    })))
    result = asyncio.run(runtime.call("delegate_investigation", task))
    assert json.loads(result)["status"] == "insufficient"
    assert len(requests) == 1
    body = requests[0].content
    assert b"DELEGATED_LINE" in body and b"CHECK_TIMEOUT" in body
    assert b"PRIVATE_PARENT_QUESTION" not in body and b"PARENT_ONLY_LINE" not in body


def test_budget_summary_excludes_foreign_evidence_and_old_model_output(api):
    _, script, requests = api
    runtime = runtime_for("local", "run", "排查订单")
    runtime.observe("first", "read_log", {}, "LOCAL_OBSERVATION")
    runtime.store.start("other", "foreign-run", "另一调查")
    runtime.store.capture("foreign-run", "other", "read_log", {}, "FOREIGN_OBSERVATION")
    script.append(completion("请核对版本。"))
    history = [{"role": "assistant", "content": "EARLIER_GUESS"}, {"role": "user", "content": "FOLLOWUP"}]
    assert "请核对版本。" in asyncio.run(runtime.final_report(history))
    assert len(requests) == 1
    body = requests[0].content
    assert b"LOCAL_OBSERVATION" in body and b"FOLLOWUP" in body
    assert b"FOREIGN_OBSERVATION" not in body and b"EARLIER_GUESS" not in body


def test_case_review_receives_only_selected_evidence_and_no_confirmation_notes(api):
    client, script, requests = api
    ident = str(uuid4())
    store = EvidenceStore()
    store.start(ident, ident, "ORIGINAL_QUESTION", {"service": "scope-only-service"})
    chosen = store.capture(ident, "one", "read_log", {"keywords": ["SELECTED_ARGUMENT"]}, "SELECTED_OBSERVATION")
    store.capture(ident, "two", "read_log", {"keywords": ["OTHER_ARGUMENT"]}, "OTHER_OBSERVATION")
    data = {
        "run_id": ident, "service": "orders", "symptom": "504", "root_cause": "CANDIDATE",
        "applicability": "同版本", "evidence_ids": [chosen["evidence_id"]],
        "confirmed_by": "author@example.invalid", "reason": "INTERNAL_NOTE", "confirm": True,
    }
    script.append(completion(json.dumps({
        "verdict": "supported", "reason": "合成复核",
        "citations": [{"evidence_id": chosen["evidence_id"], "quote": "SELECTED_OBSERVATION"}],
    })))
    url = f"/api/agent/investigations/{ident}/memory"
    saved = client.post(url, json=data)
    assert saved.status_code == 200 and saved.json()["case"]["revision"] == 1
    reused = client.post(url, json=data)
    assert reused.json()["reused"]
    assert MODEL.api_key not in saved.text + reused.text
    assert len(requests) == 1
    body = requests[0].content
    payload = json.loads(json.loads(body)["messages"][-1]["content"])
    assert payload["candidate_root_cause"] == data["root_cause"]
    evidence, = payload["current_evidence"]
    assert evidence["evidence_id"] == chosen["evidence_id"]
    assert evidence["args"] == chosen["args"] and evidence["observation"] == chosen["observation"]
    assert payload["incident_context"] == chosen["incident_context"]
    assert "incident_context" not in evidence
    for marker in ("ORIGINAL_QUESTION", "OTHER_ARGUMENT", "OTHER_OBSERVATION", data["confirmed_by"], data["reason"]):
        assert marker.encode() not in body


@pytest.mark.parametrize("status", [429, 503])
def test_managed_diagnosis_does_not_resend_on_transient_error_or_resume(api, status):
    client, script, requests = api
    ident = str(uuid4())
    script.append(httpx.Response(status, json={"error": {"message": "synthetic failure"}}))
    failure = client.post(AGENT, json=ask(ident, "模拟瞬时故障", collaboration=True))
    assert failure.status_code == 200
    snapshot = client.post(f"/api/agent/investigations/{ident}/runs/{ident}/resume")
    assert snapshot.status_code == 200
    assert any(row["event"]["type"] == "error" for row in snapshot.json()["events"])
    assert len(requests) == 1
    usage = EvidenceStore().usage(ident)
    assert usage["sdk_requests"] == 1 and not usage["usage_complete"]
    assert MODEL.api_key not in failure.text + snapshot.text
