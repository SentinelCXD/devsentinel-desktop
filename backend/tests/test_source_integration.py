"""通过真实 HTTP/SSE 验证调查只使用用户授权的日志来源。"""

from copy import deepcopy
import json
from pathlib import Path
import re
from types import SimpleNamespace
from uuid import uuid4

from fastapi.testclient import TestClient
import pytest

from server import app
from services.agent import loop
from services.agent.source_store import sources_for_investigation


def response(text=None, calls=None):
    return SimpleNamespace(
        choices=[
            SimpleNamespace(
                message=SimpleNamespace(content=text, tool_calls=calls),
                finish_reason="stop",
            )
        ],
        usage=SimpleNamespace(prompt_tokens=80, completion_tokens=20, total_tokens=100),
    )


def events(result):
    assert result.status_code == 200, result.text
    return [json.loads(line[6:]) for line in result.text.splitlines() if line.startswith("data: ")]


@pytest.fixture
def api(monkeypatch, tmp_path):
    monkeypatch.setenv("DEVSENTINEL_DATA_DIR", str(tmp_path))
    requests = []
    script = []

    async def create(**kwargs):
        requests.append(deepcopy(kwargs))
        item = script.pop(0)
        if callable(item):
            return item(kwargs)
        return item

    def first_tool_call(kwargs):
        prompt = next(
            message["content"]
            for message in kwargs["messages"]
            if message["role"] == "system"
        )
        source_id = re.search(r"S-[0-9a-f]{32}", prompt).group(0)
        return response(
            calls=[
                SimpleNamespace(
                    id="authorized-log",
                    function=SimpleNamespace(
                        name="read_authorized_log",
                        arguments=json.dumps({"source_id": source_id, "keywords": ["timeout"]}),
                    ),
                )
            ]
        )

    monkeypatch.setattr(
        loop,
        "client",
        SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create))),
    )
    monkeypatch.setattr(loop.mcp_manager, "schemas", lambda: [])
    monkeypatch.setattr(loop, "call_tool", __import__(
        "services.agent.registry", fromlist=["call_tool"]
    ).call_tool)
    return TestClient(app), script, requests, first_tool_call


def test_selected_source_is_registered_prompted_and_read_with_line_numbers(api):
    client, script, requests, first_tool_call = api
    investigation_id = str(uuid4())
    script.extend([first_tool_call, response("依据授权日志第 2 行，仍需核对配置。")])

    result = client.post(
        "/api/agent/diagnose_agent",
        json={
            "collaboration": True,
            "messages": [{
                "role": "user",
                "content": "排查订单超时",
                "investigation": {"id": investigation_id, "turn_id": investigation_id},
            }],
            "sources": [{
                "name": "selected-orders.log",
                "content": "INFO ok\nERROR timeout\nINFO recovered\n",
            }],
        },
    )
    actual = events(result)

    tool_result = next(item for item in actual if item["type"] == "tool_result")
    assert tool_result["name"] == "read_authorized_log"
    assert "selected-orders.log" in tool_result["result"]
    assert "     2: ERROR timeout" in tool_result["result"]
    assert any("read_authorized_log" in tool["function"]["name"] for tool in requests[0]["tools"])
    assert sources_for_investigation(investigation_id)[0]["name"] == "selected-orders.log"

    knowledge = client.get(f"/api/agent/investigations/{investigation_id}/knowledge").json()
    assert knowledge["sources"][0]["name"] == "selected-orders.log"
    assert knowledge["sources"][0]["source_id"] in requests[0]["messages"][0]["content"]


@pytest.mark.usefixtures("lab_git")
def test_release_example_joins_authorized_log_with_actual_git_diff_then_replays_offline(api, monkeypatch):
    from services.agent import tools

    client, script, requests, first_tool_call = api
    ident = str(uuid4())
    example = Path(__file__).resolve().parents[2] / "docs/examples/release-impact.jsonl"
    sha = "7f5ea33c80b8a30ee4e23dc8988dc2790ab135f5"

    def read_example(kwargs):
        call = first_tool_call(kwargs).choices[0].message.tool_calls[0]
        args = json.loads(call.function.arguments)
        args.pop("keywords")
        call.function.arguments = json.dumps(args)
        return response(calls=[call])

    def inspect_patch(kwargs):
        prompt = kwargs["messages"][0]["content"]
        assert "attribution_checks" in prompt and f"git_show 核对 {sha}" in prompt
        return response(calls=[SimpleNamespace(id="inspect", function=SimpleNamespace(
            name="git_show", arguments=json.dumps({"commit": sha})))])

    script.extend([read_example, inspect_patch, response("需要对照验证。")])
    actual = events(client.post("/api/agent/diagnose_agent", json={
        "collaboration": True,
        "messages": [{"role": "user", "content": "排查下单超时",
                      "investigation": {"id": ident, "turn_id": ident}}],
        "incident_context": {
            "environment": "demo", "service": "order-service", "deployment_id": "deploy-42",
            "started_at": "2026-12-16T04:01:00Z", "ended_at": "2026-12-16T04:02:00Z",
        },
        "sources": [{"name": example.name, "content": example.read_text(encoding="utf-8")}],
    }))
    assert [e["name"] for e in actual if e["type"] == "tool_result"] == ["read_authorized_log", "git_show"]
    assert actual[-1]["type"] == "done"
    monkeypatch.setattr(tools, "_git", lambda *_: pytest.fail("刷新不能重新执行 Git"))
    path = f"/api/agent/investigations/{ident}"
    knowledge = client.get(path + "/knowledge").json()
    report = client.get(path + "/rca").json()
    assert knowledge["rca_report"]["assertions"] == report["assertions"]
    assert report["schema_version"] == "1" and report["status"] == "unconfirmed"
    assert len(requests) == 3 and knowledge["case"] is None
    log_id, git_id = [row["evidence_id"] for row in report["evidence"]]
    facts = [a for a in report["assertions"] if a["text"].startswith("【")]
    diff = next(a for a in facts if a["text"].startswith("【变更 diff】"))
    assert diff["evidence_ids"] == [log_id, git_id]
    assert "记录的上版 ee3ca4" in diff["text"] and sha in diff["text"]
    assert "-REQUEST_TIMEOUT_SECONDS = 0.5" in diff["text"] and "+REQUEST_TIMEOUT_SECONDS = 0.05" in diff["text"]
    assert "src/inventory_client.py" in diff["text"]
    text = "\n".join(a["text"] for a in facts)
    assert "窗口前" in text and "请求日志与部署编号或 SHA 对应" in text
    assert "去重请求 2 个，其中 1 个出现过异常" in text and "去重 Trace 2 个" in text
    assert "staging" not in text and "deploy-99" not in text
    timeline = [a for a in facts if a["text"].startswith("【业务时间线】")]
    assert len(timeline) == 4 and all(row["evidence_ids"] == [log_id] for row in timeline)
    assert "原文件第 3 行" in timeline[0]["text"] and "原文件第 2 行" in timeline[1]["text"]
    assert "04:01:01.100000Z" in timeline[0]["text"]


@pytest.mark.usefixtures("lab_git")
def test_separate_sources_and_multicommit_diff_are_recoverable_across_single_agent_turns(api):
    """部署和业务可由不同来源提供；追问补取的跨提交差异不能反向写进旧轮次。"""
    client, script, requests, _ = api
    ident, later = str(uuid4()), str(uuid4())
    before = "ee3ca4ee1fe2be94eecfd30ee430af964fc2dc31"
    target = "10ffdda843a340a7f257271bb6ac6e2265eb848c"
    example = Path(__file__).resolve().parents[2] / "docs/examples/release-impact.jsonl"
    deploy, *business = example.read_text(encoding="utf-8").splitlines()

    def call(name, key, **args):
        return SimpleNamespace(id=key, function=SimpleNamespace(name=name, arguments=json.dumps(args)))

    def read_sources(kwargs):
        prompt = kwargs["messages"][0]["content"]
        ids = dict(re.findall(r"(S-[0-9a-f]{32}) \((\w+\.jsonl),", prompt))
        by_file = {name: source_id for source_id, name in ids.items()}
        assert set(by_file) == {"release.jsonl", "business.jsonl"}
        assert not any(t["function"]["name"] == "delegate_investigation" for t in kwargs["tools"])
        return response(calls=[
            call("read_authorized_log", "deployment", source_id=by_file["release.jsonl"]),
            call("read_authorized_log", "request", source_id=by_file["business.jsonl"],
                 request_id="req-1", end="2026-12-16T04:01:04Z"),
            call("read_authorized_log", "trace", source_id=by_file["business.jsonl"],
                 trace_id="trace-1", end="2026-12-16T04:01:04Z"),
        ])

    def compare(kwargs):
        prompt = kwargs["messages"][0]["content"]
        assert f"previous_sha={before}" in prompt and target in prompt
        return response(calls=[call("git_show", "diff", previous_sha=before, commit=target)])

    script.extend([read_sources, response("需要核对上版。"), compare, response("请核实部署。")])
    path = f"/api/agent/investigations/{ident}"

    def ask(turn_id, question, sources):
        actual = events(client.post("/api/agent/diagnose_agent", json={
            "messages": [{"role": "user", "content": question, "investigation": {"id": ident, "turn_id": turn_id}}],
            "sources": sources,
        }))
        assert not [event for event in actual if event["type"] == "error"]
        assert actual[-1]["type"] == "done"

    ask(ident, "排查请求 req-1", [
        {"name": "release.jsonl", "content": json.dumps(json.loads(deploy) | {"git_sha": target})},
        {"name": "business.jsonl", "content": "\n".join(business)},
    ])
    first = client.get(path + "/rca").json()
    assert len(first["evidence"]) == 3
    assert any("3 条业务记录" in row["text"] and "去重请求 1 个" in row["text"] for row in first["assertions"])
    assert not any(row["text"].startswith("【变更 diff】") for row in first["assertions"])
    ask(later, "补查发布差异", [])
    report = client.get(path + "/knowledge").json()["rca_report"]
    assert report["run_id"] == later and len(requests) == 4
    diff = next(a for a in report["assertions"] if a["text"].startswith("【变更 diff】"))
    assert f"{before} → {target}" in diff["text"] and "src/cache.py" in diff["text"]
    assert "src/inventory_client.py" in diff["text"]
    assert diff["evidence_ids"] == [report["evidence"][i]["evidence_id"] for i in (0, 3)]
    assert client.get(path + "/rca", params={"run_id": ident}).json()["assertions"] == first["assertions"]


def test_unqueried_attachment_does_not_inherit_lab_impact_or_change_earlier_report(api, tmp_path, monkeypatch):
    from services.agent import tools

    client, script, requests, _ = api
    ident, later = str(uuid4()), str(uuid4())
    path = f"/api/agent/investigations/{ident}/rca"
    monkeypatch.setattr(tools, "LOG_DIR", tmp_path)
    (tmp_path / "orders.log").write_text("2026-12-16 04:00:00 ERROR lab.timeout simulated\n", encoding="utf-8")
    script.extend([
        response(calls=[SimpleNamespace(id="lab", function=SimpleNamespace(
            name="read_log", arguments=json.dumps({"service": "orders"})))]),
        response("靶场样本。"),
        response("还未读取附件。"),
    ])

    def ask(turn, question, sources):
        actual = events(client.post("/api/agent/diagnose_agent", json={
            "collaboration": True,
            "messages": [{"role": "user", "content": question, "investigation": {"id": ident, "turn_id": turn}}],
            "sources": sources,
        }))
        assert actual[-1]["type"] == "done" and not any(e["type"] == "error" for e in actual)
        return client.get(path).json()

    first = ask(ident, "看一下靶场", [])
    assert any(row["text"].startswith("【影响范围】") for row in first["assertions"])
    latest = ask(later, "再看附件", [{"name": "real.log", "content": "2026-12-16T04:00:00Z status=503"}])
    assert not any(row["text"].startswith("【") for row in latest["assertions"])
    assert "没有查询记录" in "".join(latest["gaps"]) and "无法估计影响" in "".join(latest["gaps"])
    assert "没有查询记录" in requests[-1]["messages"][0]["content"]
    old = client.get(path, params={"run_id": ident}).json()
    assert (old["assertions"], old["gaps"]) == (first["assertions"], first["gaps"])
