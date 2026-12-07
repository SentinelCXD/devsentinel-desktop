"""校验资料引用是否有本次可见工具正文；语义支持仍由模型及评测复核。"""

import re

CITATION_PATTERN = r"[a-z][a-z0-9-]*#H\d+(?:\.p\d+)?"


def provided_citations(messages: list[dict]) -> set[str]:
    """只认可 search_docs 的实际 Content；Related 名称和 assistant 自述不算。"""
    calls = {call["id"]: call["function"]["name"]
             for message in messages for call in message.get("tool_calls", [])}
    provided = set()
    for message in messages:
        if message["role"] != "tool" or calls.get(message["tool_call_id"]) != "search_docs":
            continue
        for block in re.split(r"(?m)^Citation: ", message["content"])[1:]:
            citation, _, rest = block.partition("\n")
            content = re.search(r"(?:^|\n)Content: (.*)", rest, re.DOTALL)
            if content and content.group(1).split("\nSimilarity:", 1)[0].strip():
                provided.add(citation)
    return provided


def unknown_citations(answer: str, messages: list[dict]) -> list[str]:
    return sorted(set(re.findall(CITATION_PATTERN, answer)) - provided_citations(messages))


def insufficient_citation_answer(citations: list[str]) -> str:
    return ("[证据不足] 回答引用了尚未取得可见正文的资料：" + "、".join(citations)
            + "。本轮无法完成可靠的引用核对，请补查相应片段后继续诊断。")
