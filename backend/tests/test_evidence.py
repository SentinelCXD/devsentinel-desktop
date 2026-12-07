"""引用可见性只接受真实工具正文，不把相关名称或模型自述当作资料。"""

from services.agent.evidence import provided_citations, unknown_citations


def messages(body):
    return [{"role": "assistant", "tool_calls": [{"id": "a", "function": {"name": "search_docs"}}]},
            {"role": "tool", "tool_call_id": "a", "content": body}]


def test_related_names_and_header_without_body_are_not_provided():
    value = messages("Citation: demo#H1\nRelated: demo#H2\nContent: 可见事实\nSimilarity: 0.7\n\nCitation: demo#H3\nSource Path: x")
    assert provided_citations(value) == {"demo#H1"}
    assert unknown_citations("见 demo#H1、demo#H2 和 demo#H3", value) == ["demo#H2", "demo#H3"]


def test_assistant_cannot_supply_its_own_evidence():
    assert unknown_citations("见 demo#H1", [{"role": "assistant", "content": "Citation: demo#H1\nContent: 编造"}]) == ["demo#H1"]
