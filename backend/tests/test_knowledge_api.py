from copy import deepcopy
import json
from types import SimpleNamespace
from uuid import uuid4

from fastapi.testclient import TestClient
import pytest

from server import app
from services.agent import loop
from services.agent.evidence_store import EvidenceStore
from services.agent.memory_store import MemoryStore


def answer(text=None, calls=None):
    return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=text, tool_calls=calls), finish_reason="stop")],
                           usage=SimpleNamespace(prompt_tokens=80, completion_tokens=20, total_tokens=100))


@pytest.fixture
def api(monkeypatch, tmp_path):
    monkeypatch.setenv("DEVSENTINEL_DATA_DIR", str(tmp_path))
    script, requests = [], []

    async def create(**kwargs):
        requests.append(deepcopy(kwargs))
        item = script.pop(0)
        return item(kwargs) if callable(item) else item

    monkeypatch.setattr(loop, "client", SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create))))
    monkeypatch.setattr(loop, "call_tool", lambda name, args: "run=B pool=1 waiting=19; same_load=true only_change=pool:1->20 timeout:20->0")
    return TestClient(app), script, requests


def seed():
    ident, run = str(uuid4()), str(uuid4())
    store = EvidenceStore()
    store.start(ident, run, "orders 504")
    evidence = store.capture(run, "source-1", "read_log", {"service": "orders"},
                             "run=B pool=1 waiting=19; same_load=true only_change=pool:1->20 timeout:20->0")
    data = {"run_id": run, "service": "orders", "symptom": "504 timeout", "root_cause": "连接池上限过小",
            "applicability": "同服务、同版本负载下核对生效配置", "evidence_ids": [evidence["evidence_id"]],
            "confirmed_by": "本机测试用户", "reason": "复测后明确确认", "confirm": True, "expected_revision": 0}
    return ident, run, evidence, data


def review(verdict="supported"):
    def result(kwargs):
        payload = json.loads(kwargs["messages"][-1]["content"])
        evidence = payload["current_evidence"][0]
        return answer(json.dumps({"verdict": verdict, "reason": "核对现场生效值及同负载复测",
                                  "citations": [{"evidence_id": evidence["evidence_id"], "quote": evidence["observation"]}]}, ensure_ascii=False))
    return result


def test_real_sse_entry_captures_current_evidence_and_reports_usage_without_archiving(api):
    client, script, requests = api
    ident = str(uuid4())
    tc = SimpleNamespace(id="log", function=SimpleNamespace(name="read_log", arguments='{"service":"orders"}'))
    script.extend([answer(calls=[tc]), answer("连接池上限过小为候选，需要复测。")])
    response = client.post("/api/agent/diagnose_agent", json={"collaboration": True, "messages": [
        {"role": "user", "content": "orders 504", "investigation": {"id": ident, "turn_id": ident}}]})
    events = [json.loads(line[6:]) for line in response.text.splitlines() if line.startswith("data: ")]
    assert events[-1]["type"] == "done"
    assert next(e for e in events if e["type"] == "usage")["total_tokens"] == 200
    state = client.get(f"/api/agent/investigations/{ident}/knowledge").json()
    assert len(state["evidence"]) == 1 and state["case"] is None
    assert state["evidence"][0]["evidence_id"] in requests[-1]["messages"][0]["content"]
    assert state["rca_report"]["status"] == "unconfirmed"
    assert state["rca_report"]["evidence"][0]["evidence_id"] == state["evidence"][0]["evidence_id"]
    direct = client.get(f"/api/agent/investigations/{ident}/rca?run_id={ident}")
    assert direct.status_code == 200 and direct.json()["run_id"] == ident
    assert client.get("/api/agent/memory").json() == {"cases": []}


def test_explicit_confirmation_review_deduplication_correction_withdrawal_and_recall(api):
    client, script, requests = api
    ident, run, evidence, data = seed()
    script.append(review())
    url = f"/api/agent/investigations/{ident}/memory"
    first = client.post(url, json=data)
    assert first.status_code == 200, first.text
    case = first.json()["case"]
    assert case["status"] == "active" and case["revision"] == 1
    assert EvidenceStore().usage(run)["total_tokens"] == 100
    assert client.post(url, json=data).json()["reused"] is True
    assert len(requests) == 1
    changed = {**data, "root_cause": "经补充验证更正的根因", "reason": "补充验证"}
    assert client.post(url, json=changed).status_code == 409
    script.append(review())
    updated = client.post(url, json={**changed, "expected_revision": 1})
    assert updated.status_code == 200 and updated.json()["case"]["revision"] == 2
    assert MemoryStore().recall("orders 504", "other")[0]["revision"] == 2
    retracted = client.post(f"/api/agent/memory/{case['case_id']}/retract", json={
        "confirmed_by": "本机测试用户", "reason": "重新发现证据关联错误", "expected_revision": 2, "confirm": True})
    assert retracted.status_code == 200 and retracted.json()["case"]["revision"] == 3
    assert MemoryStore().recall("orders 504", "other") == []
    assert len(client.get(f"/api/agent/investigations/{ident}/knowledge").json()["revisions"]) == 3


@pytest.mark.parametrize("verdict", ["contradicted", "insufficient"])
def test_semantic_conflict_or_missing_support_never_archives(api, verdict):
    client, script, _ = api
    ident, _, _, data = seed()
    script.append(review(verdict))
    result = client.post(f"/api/agent/investigations/{ident}/memory", json=data)
    assert result.status_code == 409
    assert result.json()["detail"]["review"]["verdict"] == verdict
    assert MemoryStore().cases() == []


def test_confirmation_required_and_other_investigation_evidence_rejected_without_model(api):
    client, _, requests = api
    ident, _, _, data = seed()
    assert client.post(f"/api/agent/investigations/{ident}/memory", json={**data, "confirm": False}).status_code == 422
    foreign, _, foreign_evidence, _ = seed()
    assert foreign != ident
    result = client.post(f"/api/agent/investigations/{ident}/memory", json={**data, "evidence_ids": [foreign_evidence["evidence_id"]]})
    assert result.status_code == 422 and requests == []
    assert MemoryStore().cases() == []


def test_new_investigation_sees_history_as_reference_but_uses_current_evidence(api):
    client, script, requests = api
    ident, _, evidence, data = seed()
    MemoryStore().save(ident, {k: v for k, v in data.items() if k not in
                     {"confirm", "expected_revision", "run_id", "evidence_ids"}} | {"evidence": [evidence]}, 0)
    new_id = str(uuid4())
    script.append(answer("同样504仅提示排查方向，本次缺运行资料，证据不足。"))
    result = client.post("/api/agent/diagnose_agent", json={"collaboration": True, "messages": [
        {"role": "user", "content": "orders 504", "investigation": {"id": new_id, "turn_id": new_id}}]})
    assert result.status_code == 200
    prompt = requests[0]["messages"][0]["content"]
    assert "historical_cases" in prompt and "连接池上限过小" in prompt
    assert "不能当作本次现场证据" in prompt
    assert EvidenceStore().evidence(new_id) == [] and MemoryStore().current(new_id) is None


def test_confirmation_already_in_progress_rejects_duplicate_before_model(api):
    from services.agent.knowledge_api import _confirming
    from uuid import UUID

    client, _, requests = api
    ident, _, _, data = seed()
    _confirming.add(UUID(ident))
    try:
        result = client.post(f"/api/agent/investigations/{ident}/memory", json=data)
        assert result.status_code == 409 and requests == []
        assert MemoryStore().cases() == []
    finally:
        _confirming.discard(UUID(ident))


def test_exhausted_investigation_exposes_saved_report_without_new_model(api):
    client, _, requests = api
    ident, run, evidence, _ = seed()
    store = EvidenceStore()
    store.record_usage(run, "exhausted", "parent", {"total_tokens": 39138}, 0.1)
    result = client.get(f"/api/agent/investigations/{ident}/knowledge")
    assert result.status_code == 200
    report = result.json()["budget_report"]
    assert evidence["evidence_id"] in report and "39138" in report and "尚未确认" in report
    assert requests == [] and store.usage(run)["known_total_tokens"] == 39138
    assert MemoryStore().cases() == []


def test_prior_budget_report_survives_followup_without_including_later_evidence(api):
    client, _, requests = api
    ident, run, evidence, _ = seed()
    store = EvidenceStore()
    store.record_usage(run, "older-exhausted", "parent", {"total_tokens": 30332}, 0.1)
    later = str(uuid4())
    store.start(ident, later, "新一轮追问")
    store.capture(later, "new-tool", "read_log", {}, "later-evidence-marker")
    store.record_usage(later, "newer-ok", "parent", {"total_tokens": 100}, 0.1)
    state = client.get(f"/api/agent/investigations/{ident}/knowledge").json()
    assert state["budget_report"] is None
    assert evidence["evidence_id"] in state["budget_reports"][run]
    assert "later-evidence-marker" not in state["budget_reports"][run]
    assert later not in state["budget_reports"] and requests == []


def test_unknown_usage_does_not_become_a_known_budget_report(api):
    client, _, requests = api
    ident, run, _, _ = seed()
    store = EvidenceStore()
    store.record_usage(run, "known", "parent", {"total_tokens": 30332}, 0.1)
    store.record_usage(run, "unknown", "parent", {}, 0.1, "TimeoutError")
    state = client.get(f"/api/agent/investigations/{ident}/knowledge").json()
    assert state["budget_reports"] == {} and state["budget_report"] is None
    assert state["usage"][0]["total_tokens"] is None and requests == []
