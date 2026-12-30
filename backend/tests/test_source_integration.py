"""通过真实 HTTP/SSE 验证调查只使用用户授权的日志来源。"""

from copy import deepcopy
import json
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
