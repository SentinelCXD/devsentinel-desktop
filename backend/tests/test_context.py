"""核对真实请求副本的预算、证据保留与完整工具组，不依赖模型。"""

from copy import deepcopy
import json

import pytest

from services.agent.context import ContextBudgetError, build_context, excerpt, request_bytes


def group(call_id, content):
    return [
        {"role": "assistant", "content": None, "tool_calls": [{
            "id": call_id, "type": "function", "function": {"name": "read_log", "arguments": "{}"},
        }]},
        {"role": "tool", "tool_call_id": call_id, "content": content},
    ]


def test_old_tail_evidence_survives_without_mutating_trace():
    evidence = "tail.log:80 ERROR POOL_MAX=1 timeout"
    messages = [{"role": "system", "content": "引用原文"},
                {"role": "user", "content": "查 POOL_MAX timeout"}]
    messages += group("old", "heartbeat\n" * 400 + evidence)
    messages += group("recent", "ordinary noise\n" * 400)
    original = deepcopy(messages)
    view = build_context(messages, [], 2200)
    assert messages == original
    assert view.original_bytes > 2200 >= view.sent_bytes
    assert request_bytes(view.messages, []) == view.sent_bytes
    assert evidence in json.dumps(view.messages, ensure_ascii=False)
    ids = [call["id"] for m in view.messages for call in m.get("tool_calls", [])]
    results = [m["tool_call_id"] for m in view.messages if m["role"] == "tool"]
    assert ids == results
    assert view.messages[:2] == messages[:2]


@pytest.mark.parametrize("messages", [
    [{"role": "tool", "tool_call_id": "missing", "content": "x"}],
    group("a", "x")[:-1],
    group("a", "x") + group("a", "x"),
])
def test_incomplete_or_duplicate_groups_are_not_sent(messages):
    with pytest.raises(ContextBudgetError):
        build_context(messages, [])


def test_tool_schema_and_utf8_bytes_participate_in_budget():
    messages = [{"role": "system", "content": "必要指令"}, {"role": "user", "content": "问题"}]
    tools = [{"description": "长工具说明" * 100}]
    with pytest.raises(ContextBudgetError, match="必要上下文"):
        build_context(messages, tools, 200)


def test_oversized_history_drops_whole_old_groups():
    messages = [{"role": "system", "content": "s"}, {"role": "user", "content": "timeout"}]
    for index in range(8):
        messages += group(str(index), "noise " * 200)
    view = build_context(messages, [], 1400)
    assert view.sent_bytes <= 1400
    assert view.messages[-1]["tool_call_id"] == "7"
    assert len(view.messages) < len(messages)


def test_large_prior_question_does_not_block_followup():
    latest = {"role": "user", "content": "你依据哪一行？"}
    evidence = "2026-12-12 14:05:01 ERROR acquire timeout"
    messages = [
        {"role": "system", "content": "引用原文"},
        {"role": "user", "content": "排查连接超时。" * 1000},
        *group("prior", evidence),
        {"role": "assistant", "content": "待查连接占用"},
        latest,
    ]
    view = build_context(messages, [], 1600)
    assert view.messages[-1] == latest
    assert view.sent_bytes <= 1600
    assert any(m["role"] == "tool" and m["content"] == evidence for m in view.messages)


def test_excerpt_keeps_tail_limit_and_marks_omission():
    result = excerpt("head\n" + "无关\n" * 200 + "不能确认运行版本", 220, 12, "版本")
    assert "不能确认运行版本" in result
    assert "正文被截断" in result
    assert len(result) <= 220
    assert len(result.splitlines()) <= 12


def test_scattered_matches_never_exceed_line_budget():
    text = "\n".join(f"line:{index} " + ("ERROR version" if index % 8 == 0 else "noise") for index in range(100))
    for char_limit in (100, 250, 1000):
        result = excerpt(text, char_limit, 10, "version")
        assert len(result) <= char_limit
        assert len(result.splitlines()) <= 10
        assert "正文被截断" in result
