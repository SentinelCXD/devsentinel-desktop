"""通过真实 HTTP/SSE 和 SQLite 验证事故范围贯穿调查，不调用真实模型。"""

import asyncio
from copy import deepcopy
import json
from types import SimpleNamespace
from uuid import uuid4

from fastapi.testclient import TestClient
import pytest

from server import app
from services.agent import investigator, loop
from services.agent.evidence_store import EvidenceStore
from services.agent.incident import IncidentContext
from services.agent.orchestrator import DiagnosisRuntime, saved_evidence_report
from services.agent.storage import connect


QUESTION = "请排查订单超时"
SCOPE = {"incident_id": "INC-12", "service": "orders", "environment": "production",
         "started_at": "2026-12-24T14:00:00+08:00", "release_id": "release-12",
         "request_ids": ["req-b", "req-a"]}


def response(text=None, calls=None):
    return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=text, tool_calls=calls), finish_reason="stop")],
                           usage=SimpleNamespace(prompt_tokens=80, completion_tokens=20, total_tokens=100))


def call(name="read_log", args=None, ident="log"):
    return SimpleNamespace(id=ident, function=SimpleNamespace(name=name, arguments=json.dumps(args or {})))


def events(result):
    assert result.status_code == 200, result.text
    return [json.loads(line[6:]) for line in result.text.splitlines() if line.startswith("data: ")]


@pytest.fixture
def api(monkeypatch, tmp_path):
    monkeypatch.setenv("DEVSENTINEL_DATA_DIR", str(tmp_path))
    script, requests, executions = [], [], []

    async def create(**kwargs):
        requests.append(deepcopy(kwargs))
        item = script.pop(0)
        if isinstance(item, Exception):
            raise item
        return item(kwargs) if callable(item) else item

    def dispatch(name, args):
        executions.append((name, deepcopy(args)))
        return "observed run=B pool=1; 部署版本仍需核对"

    monkeypatch.setattr(loop, "client", SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create))))
    monkeypatch.setattr(loop, "call_tool", dispatch)
    monkeypatch.setattr(investigator, "call_tool", dispatch)
    monkeypatch.setattr(loop.mcp_manager, "schemas", lambda: [])
    return TestClient(app), script, requests, executions, tmp_path


def post(client, ident, turn=None, context=None, *, collaboration=True, question=QUESTION):
    payload = {"collaboration": collaboration, "messages": [
        {"role": "user", "content": question, "investigation": {"id": ident, "turn_id": turn or ident}},
    ]}
    if context is not None:
        payload["incident_context"] = context
    return client.post("/api/agent/diagnose_agent", json=payload)


@pytest.mark.parametrize("collaboration", [False, True])
def test_http_scope_reaches_parent_and_persisted_evidence_without_changing_tool_arguments(api, collaboration):
    client, script, requests, executions, _ = api
    script.extend([response(calls=[call(args={"keywords": ["timeout"]})]), response("候选原因需核对实际版本。")])
    ident = str(uuid4())
    actual = events(post(client, ident, context=SCOPE, collaboration=collaboration))
    canonical = IncidentContext(**SCOPE).as_data()
    scope = next(e["data"] for e in actual if e.get("name") == "incident_context" and e["type"] == "step_result")
    assert scope == {"investigation_id": ident, "run_id": ident, "incident_context": canonical, "scope_status": "user_declared"}
    assert actual[-1] == {"type": "done"}
    assert "不是已验证证据" in requests[0]["messages"][0]["content"]
    assert '"release_id": "release-12"' in requests[0]["messages"][0]["content"]
    names = {tool["function"]["name"] for tool in requests[0]["tools"]}
    assert ("delegate_investigation" in names) is collaboration
    assert executions == [("read_log", {"keywords": ["timeout"]})]
    state = client.get(f"/api/agent/investigations/{ident}/knowledge").json()
    assert state["incident_context"] == canonical
    assert state["evidence"][0]["incident_context"] == canonical
    assert state["evidence"][0]["investigation_id"] == ident
    assert EvidenceStore().run_context(ident).as_data() == canonical


def test_followup_retry_replay_and_other_investigation_keep_their_own_scope(api):
    client, script, requests, executions, _ = api
    ident, other = str(uuid4()), str(uuid4())
    script.extend([response("首轮"), response("追问"), response("等价范围"), response("其他调查")])
    events(post(client, ident, context=SCOPE))
    events(post(client, ident, str(uuid4()), question="补查实际配置"))
    last = str(uuid4())
    equivalent = {**SCOPE, "started_at": "2026-12-24T06:00:00Z", "request_ids": ["req-a", "req-b", "req-a"]}
    events(post(client, ident, last, equivalent, question="核对发布"))
    conflict = events(post(client, ident, str(uuid4()), {**SCOPE, "environment": "staging"}))
    assert next(e for e in conflict if e["type"] == "error")["code"] == "incident_context_conflict"
    assert len(requests) == 3 and executions == []
    replay = events(post(client, ident, last, equivalent, question="核对发布"))
    assert next(e["text"] for e in replay if e["type"] == "content") == "等价范围"
    assert len(requests) == 3
    events(post(client, other, context={"service": "inventory", "environment": "staging"}))
    assert '"service": "inventory"' in requests[-1]["messages"][0]["content"]
    assert "release-12" not in json.dumps(requests[-1], ensure_ascii=False)
    assert EvidenceStore().context(ident).environment == "production"
    assert EvidenceStore().context(other).environment == "staging"
    with connect() as db:
        assert db.execute("SELECT count(*) FROM incident_run_contexts WHERE investigation_id=?", (ident,)).fetchone()[0] == 3


@pytest.mark.parametrize("bad", [
    {"environment": ""}, {"started_at": "2026-12-24T12:00:00"},
    {"started_at": "2026-12-24T14:00:00Z", "ended_at": "2026-12-24T13:00:00Z"},
    {"unknown_field": "production"}, {"request_ids": ["x" * 201]},
])
def test_invalid_request_is_rejected_before_database_models_or_tools(api, bad):
    client, _, requests, executions, root = api
    result = post(client, str(uuid4()), context=bad)
    assert result.status_code == 422
    assert requests == executions == []
    assert not (root / "investigations.sqlite3").exists()


@pytest.mark.parametrize("collaboration", [False, True])
def test_ad_hoc_context_request_allocates_a_stable_investigation_identity(api, collaboration):
    client, script, requests, _, _ = api
    script.append(response("待核对现场"))
    result = client.post("/api/agent/diagnose_agent", json={"messages": [{"role": "user", "content": QUESTION}],
        "collaboration": collaboration, "incident_context": SCOPE})
    scope = next(e["data"] for e in events(result) if e["type"] == "step_result" and e.get("name") == "incident_context")
    assert scope["investigation_id"] == scope["run_id"]
    assert EvidenceStore().run_context(scope["run_id"]).as_data() == scope["incident_context"]
    assert len(requests) == 1


def test_context_and_first_turn_roll_back_together_on_storage_failure(api):
    from services.agent.investigation import _open_db

    client, script, requests, _, _ = api
    ident = str(uuid4())
    with _open_db() as db:
        db.execute("""CREATE TRIGGER reject_turn BEFORE INSERT ON investigation_turns
                      BEGIN SELECT RAISE(ABORT, 'failed first turn'); END""")
    failed = events(post(client, ident, context=SCOPE))
    assert failed[0]["code"] == "investigation_storage" and requests == []
    with _open_db() as db:
        assert db.execute("SELECT count(*) FROM incident_contexts").fetchone()[0] == 0
        assert db.execute("SELECT count(*) FROM incident_run_contexts").fetchone()[0] == 0
        db.execute("DROP TRIGGER reject_turn")
    script.append(response("重试成功"))
    assert any(e.get("text") == "重试成功" for e in events(post(client, ident, context=SCOPE)))


def test_v06_database_is_readable_and_late_context_cannot_relabel_its_evidence(api):
    import sqlite3

    client, script, requests, _, root = api
    ident = str(uuid4())
    with sqlite3.connect(root / "investigations.sqlite3") as db:
        db.execute("""CREATE TABLE investigation_turns (
            sequence INTEGER PRIMARY KEY, investigation_id TEXT NOT NULL, turn_id TEXT NOT NULL,
            messages TEXT NOT NULL, UNIQUE(investigation_id, turn_id))""")
        db.execute("INSERT INTO investigation_turns(investigation_id,turn_id,messages) VALUES (?,?,?)",
                   (ident, ident, json.dumps([{"role": "user", "content": QUESTION}, {"role": "assistant", "content": "旧回答"}])))
        db.execute("CREATE TABLE diagnosis_runs(run_id TEXT PRIMARY KEY, investigation_id TEXT NOT NULL, question TEXT NOT NULL)")
        db.execute("INSERT INTO diagnosis_runs VALUES (?,?,?)", (ident, ident, QUESTION))
        db.execute("""CREATE TABLE diagnosis_evidence(evidence_id TEXT PRIMARY KEY, run_id TEXT NOT NULL,
            tool_call_id TEXT NOT NULL, tool TEXT NOT NULL, args TEXT NOT NULL, observation TEXT NOT NULL, UNIQUE(run_id,tool_call_id))""")
        db.execute("INSERT INTO diagnosis_evidence VALUES (?,?,?,?,?,?)", ("E-legacy", ident, "log", "read_log", "{}", "旧证据"))
    before = client.get(f"/api/agent/investigations/{ident}/knowledge").json()
    assert before["incident_context"] is None
    assert "incident_context" not in before["evidence"][0]
    result = events(post(client, ident, str(uuid4()), SCOPE))
    assert next(e for e in result if e["type"] == "error")["code"] == "incident_context_conflict"
    assert requests == []
    script.append(response("旧调查仍可追问"))
    events(post(client, ident, str(uuid4())))
    after = client.get(f"/api/agent/investigations/{ident}/knowledge").json()
    assert before["evidence"] == after["evidence"] and after["incident_context"] is None


def test_child_and_archive_review_receive_the_same_scope_once(api):
    client, script, requests, _, _ = api
    ident = str(uuid4())

    def child_answer(kwargs):
        body = next(m["content"] for m in kwargs["messages"] if m["role"] == "tool")
        evidence_id = body.splitlines()[0].split(": ", 1)[1]
        return response(json.dumps({"status": "candidate", "summary": "缺实际版本映射", "evidence_ids": [evidence_id], "gaps": ["需现场复测"]}))

    def review(kwargs):
        payload = json.loads(kwargs["messages"][-1]["content"])
        assert payload["incident_context"] == IncidentContext(**SCOPE).as_data()
        assert all("incident_context" not in row for row in payload["current_evidence"])
        row = payload["current_evidence"][0]
        return response(json.dumps({"verdict": "insufficient", "reason": "还需验证实际发布", "citations": [
            {"evidence_id": row["evidence_id"], "quote": row["observation"]}]}))

    script.extend([response(calls=[call("delegate_investigation", {"goal": "核对发布和日志"})]),
                   response(calls=[call()]), child_answer, response("候选原因，仍需验证。"), review])
    events(post(client, ident, context=SCOPE))
    child_payload = json.loads(requests[1]["messages"][-1]["content"])
    assert child_payload["incident_context"] == IncidentContext(**SCOPE).as_data()
    state = client.get(f"/api/agent/investigations/{ident}/knowledge").json()
    result = client.post(f"/api/agent/investigations/{ident}/memory", json={
        "run_id": ident, "service": "orders", "symptom": "timeout", "root_cause": "池上限过小",
        "applicability": "同环境同负载核对", "evidence_ids": [state["evidence"][0]["evidence_id"]],
        "confirmed_by": "测试用户", "reason": "请求复核", "confirm": True,
    })
    assert result.status_code == 409 and len(requests) == 5
    assert client.get("/api/agent/memory").json() == {"cases": []}


def test_budget_report_and_model_summary_preserve_the_run_scope(api):
    _, script, requests, _, _ = api
    runtime = DiagnosisRuntime("A", "run-A", QUESTION, loop.client.chat.completions.create, budget=10000, incident_context=SCOPE)
    runtime.store.capture("run-A", "log", "read_log", {}, "observed pool=1")
    runtime.store.record_usage("run-A", "first", "parent", {"total_tokens": 3000}, 0.1)
    script.append(response("报告仍需核对现场版本。"))
    report = asyncio.run(runtime.final_report([{"role": "user", "content": QUESTION}]))
    assert report.startswith("[阶段性报告")
    assert json.loads(requests[-1]["messages"][-1]["content"])["incident_context"] == IncidentContext(**SCOPE).as_data()
    fallback = saved_evidence_report(runtime.store, "A", "run-A")
    assert "release-12" in fallback and "用户声明" in fallback and "根因尚未确认" in fallback
    restored = DiagnosisRuntime("A", "run-A", QUESTION, runtime.create)
    assert restored.incident_context == runtime.incident_context


def test_context_is_not_duplicated_per_selected_evidence_in_child_context(api):
    _, script, requests, _, _ = api
    scope = IncidentContext(service="orders", request_ids=[f"req-{i}-" + "x" * 140 for i in range(45)])
    runtime = DiagnosisRuntime("A", "run-A", QUESTION, loop.client.chat.completions.create, incident_context=scope)
    selected = [runtime.store.capture("run-A", f"log-{i}", "read_log", {}, f"observed-{i}")["evidence_id"] for i in range(8)]
    script.append(response(json.dumps({"status": "insufficient", "summary": "需补查", "evidence_ids": selected, "gaps": ["需验证"]})))
    result = json.loads(asyncio.run(runtime.call("delegate_investigation", {"goal": "核对范围", "evidence_ids": selected})))
    assert result["status"] == "insufficient"
    payload = json.loads(requests[0]["messages"][-1]["content"])
    assert payload["incident_context"] == scope.as_data()
    assert len(payload["current_evidence"]) == 8
    assert all("incident_context" not in row for row in payload["current_evidence"])


def test_optional_scope_is_documented_only_on_the_diagnosis_request():
    schemas = app.openapi()["components"]["schemas"]
    assert "incident_context" in schemas["DiagnosisRequest"]["properties"]
    assert "incident_context" not in schemas["ChatRequest"]["properties"]
