"""仅压缩发往模型的副本：保留原始轨迹，并按完整工具轮次管理上下文。"""

from copy import deepcopy
from dataclasses import dataclass
import json
import re


class ContextBudgetError(ValueError):
    """必要指令或最近完整调用组无法容纳时，停止而不发送破损消息。"""


def message_dict(message) -> dict:
    """兼容 SDK 消息与测试 fake，仅发送协议需要的字段。"""
    if isinstance(message, dict):
        return deepcopy(message)
    result = {"role": "assistant", "content": message.content}
    if message.tool_calls:
        result["tool_calls"] = [{
            "id": call.id, "type": "function", "function": {
                "name": call.function.name, "arguments": call.function.arguments,
            },
        } for call in message.tool_calls]
    return result


def request_bytes(messages: list[dict], tools: list[dict]) -> int:
    """显式使用序列化 UTF-8 字节预算，不冒充 provider 的精确 token 计数。"""
    return len(json.dumps({"messages": messages, "tools": tools}, ensure_ascii=False).encode("utf-8"))


def excerpt(text: str, char_limit: int, line_limit: int = 80, query: str = "") -> str:
    """节选原始行并显式标记遗漏；同时照顾开头、尾部限制和查询相关行。"""
    if len(text) <= char_limit and len(text.splitlines()) <= line_limit:
        return text
    marker = "\n...（正文被截断，以下为原文节选）...\n"
    available = max(0, char_limit - len(marker))
    if available < 20 or line_limit < 3:
        return text[:max(0, available)] + marker.strip()[:char_limit - available]
    lines = text.splitlines()
    if len(lines) > line_limit:
        words = set(re.findall(r"[A-Za-z0-9_]{2,}|[\u4e00-\u9fff]{2}", query))
        priority = []
        for index, line in enumerate(lines):
            score = sum(word.lower() in line.lower() for word in words)
            score += 2 * bool(re.search(r"不能|不足|未确认|未提供|边界|ERROR|WARNING|Traceback|False", line))
            # 首尾通常承载主题和适用限制；保留命中行附近的原始上下文。
            if score:
                priority.append((score, index))
        selected = {0, len(lines) - 1}
        for _, index in sorted(priority, key=lambda item: (-item[0], item[1])):
            group = set(range(max(0, index - 1), min(len(lines), index + 2)))
            if len(selected | group) <= max(2, (line_limit - 1) // 2):
                selected |= group
        for index in range(len(lines)):
            if len(selected) >= max(2, (line_limit - 1) // 2):
                break
            selected.add(index)
        pieces, previous = [], -2
        for index in sorted(selected):
            if previous >= 0 and index != previous + 1:
                pieces.append(marker.strip())
            pieces.append(lines[index])
            previous = index
        text = "\n".join(pieces)
    if len(text) > char_limit:
        head = available * 2 // 3
        text = text[:head] + marker + text[-(available - head):]
    elif marker not in text:
        # 仅行数超限时也明确说明已省略正文。
        text = text.rstrip() + marker
    # 字符节选可能额外引入一行遗漏提示；仍保持最终行数上限。
    output_lines = text.splitlines()
    while len(output_lines) > line_limit:
        middle = len(output_lines) // 2
        if "正文被截断" in output_lines[middle] and middle + 1 < len(output_lines):
            middle += 1
        output_lines.pop(middle)
    return "\n".join(output_lines)[:char_limit]


def _groups(messages: list[dict]) -> list[list[dict]]:
    groups, pending, seen = [], set(), set()
    for message in messages:
        if message["role"] == "tool":
            call_id = message["tool_call_id"]
            if call_id not in pending:
                raise ContextBudgetError("工具结果缺少对应调用或重复回填")
            groups[-1].append(message)
            pending.remove(call_id)
            continue
        if pending:
            raise ContextBudgetError("工具调用结果未完整回填")
        groups.append([message])
        for call in message.get("tool_calls", []):
            if call["id"] in seen:
                raise ContextBudgetError("工具调用 ID 重复")
            seen.add(call["id"])
            pending.add(call["id"])
    if pending:
        raise ContextBudgetError("工具调用缺少结果")
    return groups


@dataclass
class ContextView:
    messages: list[dict]
    original_bytes: int
    sent_bytes: int


def build_context(messages: list, tools: list[dict], byte_budget: int = 64000) -> ContextView:
    """先压缩结果，仍超限才按证据相关性删除旧完整组；最新组始终保留。"""
    normalized = [message_dict(message) for message in messages]
    groups = _groups(normalized)
    original = request_bytes(normalized, tools)
    if original <= byte_budget:
        return ContextView(normalized, original, original)
    latest_user = next((message for message in reversed(normalized) if message["role"] == "user"), None)
    query = " ".join(message.get("content") or "" for message in normalized if message["role"] == "user")
    def flatten():
        return [message for group in groups for message in group]
    for limit in (1600, 800, 360):
        for group in groups:
            for message in group:
                if message["role"] == "tool":
                    message["content"] = excerpt(message["content"], limit, 20, query)
                elif (message is not latest_user and message["role"] in {"assistant", "user"}
                      and message.get("content")):
                    message["content"] = excerpt(message["content"], limit, 20, query)
        if request_bytes(flatten(), tools) <= byte_budget:
            break
    words = set(re.findall(r"[A-Za-z0-9_]{2,}|[\u4e00-\u9fff]{2}", query))
    while request_bytes(flatten(), tools) > byte_budget:
        candidates = []
        for index, group in enumerate(groups[:-1]):
            if any(message is latest_user or message["role"] in {"system", "developer"} for message in group):
                continue
            text = " ".join(message.get("content") or "" for message in group)
            score = sum(word.lower() in text.lower() for word in words)
            candidates.append((score, index))
        if not candidates:
            raise ContextBudgetError("必要上下文超过字节预算，请缩短问题或工具说明")
        _, index = min(candidates)
        groups.pop(index)
    result = flatten()
    _groups(result)
    return ContextView(result, original, request_bytes(result, tools))
