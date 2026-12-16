"""只替换脚本模型与临时工单目录，观察现有审批循环的真实挂起和副作用。"""
import asyncio
from copy import deepcopy
import json
from types import SimpleNamespace
from pytest import MonkeyPatch
from services.agent import loop, registry, tools

def response(content=None, tool_calls=None):
    return SimpleNamespace(
        choices=[SimpleNamespace(message=SimpleNamespace(content=content, tool_calls=tool_calls))],
        usage=SimpleNamespace(total_tokens=100),
    )

async def approval_case(result, approved, output):
    arguments = {
        "title": result["title"], "severity": "high",
        "root_cause": result["root_cause"], "suggested_fix": result["suggested_fix"],
    }
    ticket_dir = output / "tickets"
    executions, dispatches, requests, events, snapshots = [], [], [], [], []

    def counted_ticket(**kwargs):
        executions.append(deepcopy(kwargs))
        return tools.draft_ticket(**kwargs)

    def record_dispatch(name, args):
        dispatches.append({"name": name, "args": deepcopy(args)})
        return registry.call_tool(name, args)

    async def create(**kwargs):
        requests.append(deepcopy(kwargs["messages"]))
        if len(requests) == 1:
            call = SimpleNamespace(id="reporter_lab_ticket", function=SimpleNamespace(
                name="draft_ticket", arguments=json.dumps(arguments, ensure_ascii=False),
            ))
            return response(tool_calls=[call])
        return response(content="本地脚本模型已收到工具处理结果。")

    def snapshot(stage):
        snapshots.append({
            "stage": stage, "tool_executions": len(executions),
            "files": [p.name for p in sorted(ticket_dir.glob("*.md"))],
        })

    with MonkeyPatch.context() as patch:
        patch.setattr(loop, "client", SimpleNamespace(
            chat=SimpleNamespace(completions=SimpleNamespace(create=create)),
        ))
        patch.setattr(tools, "TICKET_DIR", ticket_dir)
        patch.setattr(loop, "call_tool", record_dispatch)
        patch.setitem(registry.TOOL_REGISTRY, "draft_ticket", {
            **registry.TOOL_REGISTRY["draft_ticket"], "func": counted_ticket,
        })
        snapshot("before")
        stream = loop.agent_loop("本地合成样例：观察工单审批行为")
        try:
            async for event in stream:
                events.append(event)
                if event["type"] == "approval_required":
                    # 继续消费一次，让循环实际运行到 await_approval 并等待。
                    continuation = asyncio.create_task(anext(stream))
                    await asyncio.sleep(0)
                    snapshot("waiting_for_approval")
                    snapshots[-1]["consumer_is_waiting"] = not continuation.done()
                    snapshots[-1]["approval_future_pending"] = not loop._pending_approvals[
                        event["approval_id"]
                    ].done()
                    assert snapshots[-1]["consumer_is_waiting"]
                    assert snapshots[-1]["tool_executions"] == 0
                    assert snapshots[-1]["files"] == []
                    assert loop.resolve_approval(event["approval_id"], approved)
                    events.append(await asyncio.wait_for(continuation, timeout=5))
            snapshot("approved" if approved else "rejected")
        finally:
            await stream.aclose()

    expected = 1 if approved else 0
    assert len(executions) == len(list(ticket_dir.glob("*.md"))) == expected
    assert len(requests) == 2
    observations = [m for m in requests[1] if m.get("role") == "tool"]
    assert len(observations) == 1
    assert observations[0]["tool_call_id"] == "reporter_lab_ticket"
    observed_result = next(event for event in events if event["type"] == "tool_result")
    assert observed_result["id"] == observations[0]["tool_call_id"]
    assert observed_result["result"] == observations[0]["content"][:2000]
    assert observations[0]["content"].startswith("[工单已创建]" if approved else "[错误]")
    assert not loop._pending_approvals
    return {
        "approved": approved, "scope": "真实 agent_loop、registry 和 draft_ticket；脚本模型；进程内审批决议",
        "snapshots": snapshots, "events": events,
        "executions": executions, "dispatches": dispatches,
        "next_model_tool_messages": observations,
    }
