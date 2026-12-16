"""用脚本模型与真实只读日志工具复现主从调查和记忆闭环，不请求真实模型。"""

import argparse
import json
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
from uuid import uuid4


def install_demo(data_dir: Path):
    os.environ["DEVSENTINEL_DATA_DIR"] = str(data_dir)
    from services.agent import loop, tools
    from server import app

    logs = data_dir / "synthetic-logs"
    logs.mkdir(parents=True, exist_ok=True)
    (logs / "orders.log").write_text(
        "2026-12-16 10:00:00 ERROR service=orders run=demo pool=1 concurrent_requests=20 "
        "borrowed_total=500 returned_total=500 active_after_idle_60s=0 acquire_timeout=20\n"
        "2026-12-16 10:01:00 INFO service=orders run=demo same_version=true same_load=true "
        "only_change=pool:1->20 acquire_timeout=0\n", encoding="utf-8")
    tools.LOG_DIR = logs

    def response(content=None, name=None, args=None):
        calls = [SimpleNamespace(id=f"demo-{uuid4().hex}", function=SimpleNamespace(
            name=name, arguments=json.dumps(args or {}, ensure_ascii=False)))] if name else None
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=content, tool_calls=calls), finish_reason="stop")],
                               usage=SimpleNamespace(prompt_tokens=200, completion_tokens=100, total_tokens=300))

    async def create(**kwargs):
        messages = kwargs["messages"]
        if "candidate_root_cause" in messages[-1]["content"]:
            payload = json.loads(messages[-1]["content"])
            evidence = payload["current_evidence"][0]
            verdict = "contradicted" if "泄漏" in payload["candidate_root_cause"] else "supported"
            return response(json.dumps({"verdict": verdict, "reason": "合成复核：借还平衡；相同版本负载下仅调整池上限后超时消失。",
                "citations": [{"evidence_id": evidence["evidence_id"], "quote": evidence["observation"]}]}, ensure_ascii=False))
        observations = [row for row in messages if row["role"] == "tool"]
        if "你是只读调查子 Agent" in messages[0]["content"]:
            if not observations:
                return response(name="read_log", args={"service": "orders"})
            ident = observations[-1]["content"].splitlines()[0].split(": ", 1)[1]
            return response(json.dumps({"status": "candidate", "summary": "合成现场池上限为1；请主 Agent 回查借还与复测原文。",
                                       "evidence_ids": [ident], "gaps": []}, ensure_ascii=False))
        calls = {call["id"]: call["function"]["name"] for row in messages for call in row.get("tool_calls", [])}
        delegated = next((row for row in observations if calls.get(row["tool_call_id"]) == "delegate_investigation"), None)
        if delegated is None:
            return response(name="delegate_investigation", args={"goal": "核对本次 orders 的生效池上限、连接借还与单变量复测"})
        looked_up = any(calls.get(row["tool_call_id"]) == "get_evidence" for row in observations)
        if not looked_up:
            ident = json.loads(delegated["content"])["evidence_ids"][0]
            return response(name="get_evidence", args={"evidence_id": ident})
        ident = json.loads(delegated["content"])["evidence_ids"][0]
        return response(f"合成演示：依据 {ident}，本次借还500/500，空闲后占用为0；池上限为1。"
                        "相同版本和负载下仅将上限从1改为20，超时降为0，支持连接池上限过小。"
                        "历史案例仅供参考；如需归档，请核对原文后在下方明确确认。")

    loop.client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))
    return app


def smoke(app) -> None:
    from fastapi.testclient import TestClient
    from services.agent.evidence_store import EvidenceStore

    client, ident = TestClient(app), str(uuid4())
    result = client.post("/api/agent/diagnose_agent", json={"collaboration": True, "messages": [
        {"role": "user", "content": "orders 504", "investigation": {"id": ident, "turn_id": ident}}]})
    events = [json.loads(line[6:]) for line in result.text.splitlines() if line.startswith("data: ")]
    assert events[-1]["type"] == "done" and not any(row["type"] == "error" for row in events), events
    state = client.get(f"/api/agent/investigations/{ident}/knowledge").json()
    evidence = state["evidence"]
    assert len(evidence) == 1 and state["case"] is None
    draft = {"run_id": ident, "service": "orders", "symptom": "504 timeout", "root_cause": "连接池上限过小导致获取超时",
             "applicability": "同版本同负载复测；新调查需核对生效配置", "evidence_ids": [evidence[0]["evidence_id"]],
             "confirmed_by": "synthetic-demo-reviewer", "reason": "合成演示明确确认", "confirm": True}
    archived = client.post(f"/api/agent/investigations/{ident}/memory", json=draft)
    assert archived.status_code == 200, archived.text
    saved = archived.json()["case"]
    from services.agent.memory_store import MemoryStore

    assert MemoryStore().recall("orders 504", "next-investigation")[0]["case_id"] == saved["case_id"]
    assert client.post(f"/api/agent/investigations/{ident}/memory", json=draft).json()["reused"]
    assert client.post(f"/api/agent/memory/{saved['case_id']}/retract", json={
        "expected_revision": 1, "confirmed_by": "synthetic-demo-reviewer", "reason": "演示撤回", "confirm": True}).status_code == 200
    assert MemoryStore().recall("orders 504", "next-investigation") == []
    print(json.dumps({"passed": True, "real_model_requests": 0, "investigation_id": ident,
                      "evidence_count": len(evidence), "scripted_usage": EvidenceStore().usage(ident),
                      "checks": ["parent_child", "evidence_lookup", "explicit_confirmation", "recall", "deduplication", "withdrawal"]}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--serve", action="store_true")
    parser.add_argument("--port", type=int, default=18001)
    parser.add_argument("--data-dir", type=Path)
    args = parser.parse_args()
    directory = args.data_dir or Path(tempfile.mkdtemp(prefix="devsentinel-collaboration-demo-"))
    application = install_demo(directory)
    print(f"合成演示数据目录：{directory}；真实模型请求为0", flush=True)
    if args.serve:
        import uvicorn
        uvicorn.run(application, host="127.0.0.1", port=args.port, lifespan="off")
    else:
        smoke(application)
