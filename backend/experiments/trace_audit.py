"""完整轨迹的关联检查；错误结果也必须有唯一对应调用。"""


def check_tool_pairs(events: list[dict]) -> bool:
    tool_calls: dict[str, str] = {}
    tool_results: dict[str, str] = {}

    for event in events:
        event_type = event.get("type")
        if event_type not in ("tool_call", "tool_result"):
            continue

        call_id = event.get("id")
        tool_name = event.get("name")
        if not call_id or not tool_name:
            return False

        if event_type == "tool_call":
            if call_id in tool_calls:
                return False
            tool_calls[call_id] = tool_name
        elif event_type == "tool_result":
            if call_id in tool_results:
                return False
            tool_results[call_id] = tool_name

    if not tool_calls and not tool_results:
        return True

    if tool_calls.keys() != tool_results.keys():
        return False

    for call_id, call_name in tool_calls.items():
        if tool_results[call_id] != call_name:
            return False

    return True


def check_results_visible(messages: list[dict], results: list[dict]) -> bool:
    """按 ID 核对完整正文，避免事件已发出却漏回填或回填内容被改动。"""
    expected: dict[str, str] = {}
    visible: dict[str, str] = {}

    for result in results:
        call_id = result.get("id")
        content = result.get("result")
        if not isinstance(call_id, str) or not call_id or not isinstance(content, str):
            return False
        if call_id in expected:
            return False
        expected[call_id] = content

    for message in messages:
        if message.get("role") != "tool":
            continue
        call_id = message.get("tool_call_id")
        content = message.get("content")
        if not isinstance(call_id, str) or not call_id or not isinstance(content, str):
            return False
        if call_id in visible:
            return False
        visible[call_id] = content

    return visible == expected
