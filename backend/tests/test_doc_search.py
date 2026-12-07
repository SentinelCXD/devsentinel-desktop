"""用假检索核对工具契约，避免测试依赖数据库、模型或本地密码。"""

import pytest

from services.agent import doc_search
from services.agent.registry import call_tool, tool_schemas


@pytest.fixture
def fake_retrieval(monkeypatch):
    calls = []
    hit = {
        "citation": "example#H2",
        "source_path": "corpus/example.md",
        "section": "证据边界",
        "kind": "synthetic_distractor",
        "review_status": "draft_pending_human_review",
        "context": "合成案例，不能用作当前订单故障的实际证据。",
        "content": "连接超时不能单独证明连接泄漏。",
        "similarity": 0.7,
    }

    def retrieve(query, top_k):
        calls.append((query, top_k))
        return [hit.copy()]

    monkeypatch.setattr(doc_search, "retrieve_from_store", retrieve)
    return calls, hit


def test_dispatch_preserves_evidence_and_uses_validated_args(fake_retrieval):
    calls, hit = fake_retrieval
    result = call_tool("search_docs", {"query": "  订单连接超时  "})

    assert calls == [("订单连接超时", 3)]
    assert result.startswith("[检索结果]")
    for field in ("citation", "source_path", "section", "kind", "review_status", "context", "content"):
        assert hit[field] in result


@pytest.mark.parametrize("arguments", [
    {},
    {"query": ""},
    {"query": " \t\n "},
    {"query": "订单连接超时", "top_k": 0},
    {"query": "订单连接超时", "top_k": 6},
])
def test_invalid_dispatch_never_runs_retrieval(fake_retrieval, arguments):
    calls, _ = fake_retrieval
    result = call_tool("search_docs", arguments)

    assert result.startswith("[错误] 参数校验失败")
    assert calls == []


@pytest.mark.parametrize("query, top_k", [
    ("", 3),
    (" \t\n ", 3),
    (None, 3),
    ("订单连接超时", 0),
    ("订单连接超时", 6),
])
def test_invalid_direct_call_returns_error_before_retrieval(fake_retrieval, query, top_k):
    calls, _ = fake_retrieval
    result = doc_search.search_docs(query, top_k)

    assert isinstance(result, str)
    assert result.startswith("[错误]")
    assert calls == []


def test_empty_results_are_distinct_from_execution_failure(monkeypatch):
    monkeypatch.setattr(doc_search, "retrieve_from_store", lambda query, top_k: [])
    assert doc_search.search_docs("订单连接超时").startswith("[未命中]")


@pytest.mark.parametrize("error", [
    ConnectionError("模拟连接失败"),
    FileNotFoundError("模拟语料文件缺失"),
    ValueError("当前语料/模型快照尚未完整入库，请先运行 ingest"),
])
def test_retrieval_failure_returns_error_without_raising(monkeypatch, error):
    def fail(query, top_k):
        raise error

    monkeypatch.setattr(doc_search, "retrieve_from_store", fail)
    result = doc_search.search_docs("订单连接超时")

    assert isinstance(result, str)
    assert result.startswith("[错误]")
    assert "[未命中]" not in result


@pytest.mark.parametrize("length, truncated", [(899, False), (900, False), (901, True)])
def test_body_limit_preserves_metadata_and_marks_incomplete_evidence(fake_retrieval, length, truncated):
    _, hit = fake_retrieval
    hit["content"] = "证" * length

    result = doc_search.format_hit(hit)

    assert ("正文被截断" in result) is truncated
    body = result.split("Content: ", 1)[1].split("\nSimilarity: ", 1)[0]
    assert len(body) <= 900
    assert body.startswith("证" * 50) and body.endswith("证" * 50)
    if not truncated:
        assert body == hit["content"]
    for field in ("citation", "review_status", "kind", "context"):
        assert hit[field] in result


@pytest.mark.parametrize("context", ["长" * 10000, "上下文\n" * 200])
def test_global_output_limit_marks_truncation(fake_retrieval, context):
    _, hit = fake_retrieval
    hit["context"] = context

    result = doc_search.search_docs("订单连接超时")

    assert "[已截断" in result
    assert len(result) < 4200
    assert len(result.splitlines()) <= 81


def test_schema_exposes_query_and_bounded_top_k():
    schema = next(item["function"] for item in tool_schemas() if item["function"]["name"] == "search_docs")
    parameters = schema["parameters"]

    assert set(parameters["properties"]) == {"query", "top_k"}
    assert parameters["required"] == ["query"]
    assert parameters["properties"]["top_k"]["minimum"] == 1
    assert parameters["properties"]["top_k"]["maximum"] == 5


def test_five_long_hits_keep_every_citation_scope_and_tail(monkeypatch, fake_retrieval):
    _, hit = fake_retrieval
    hits = [{**hit, "citation": f"example#H{index}", "content": "开头\n" + "正文\n" * 500 + "不能确认实际根因"}
            for index in range(1, 6)]
    monkeypatch.setattr(doc_search, "retrieve_from_store", lambda *args: hits)
    result = call_tool("search_docs", {"query": "根因限制", "top_k": 5})
    assert len(result) <= 4000
    assert len(result.splitlines()) <= 80
    for item in hits:
        assert "Citation: " + item["citation"] in result
    assert result.count("Kind: synthetic_distractor") == 5
    assert result.count("不能确认实际根因") == 5
    assert "正文被截断" in result


def test_related_names_are_distinct_from_provided_body(fake_retrieval):
    _, hit = fake_retrieval
    hit["related_citations"] = ["example#H2.p2"]
    result = call_tool("search_docs", {"query": "边界"})
    assert "Related: example#H2.p2（仅名称，需补查正文）" in result
    assert "Citation: example#H2.p2" not in result


def test_vector_rollback_keeps_exact_citation_lookup(monkeypatch):
    from rag import store
    calls = []
    monkeypatch.setenv("DEVSENTINEL_RAG_RETRIEVAL", "vector")
    monkeypatch.setattr(store, "prepare", lambda: ({}, [], "s", None, []))
    monkeypatch.setattr(store, "retrieve", lambda **kwargs: calls.append("vector") or [])
    monkeypatch.setattr(store, "retrieve_hybrid", lambda **kwargs: calls.append("exact") or [])
    assert doc_search.retrieve_from_store("连接问题", 3) == []
    assert doc_search.retrieve_from_store("demo#H2", 3) == []
    assert calls == ["vector", "exact"]


def test_invalid_retrieval_mode_returns_error_without_loading_model(monkeypatch):
    from rag import store
    monkeypatch.setenv("DEVSENTINEL_RAG_RETRIEVAL", "typo")
    monkeypatch.setattr(store, "prepare", lambda: pytest.fail("配置错误不应加载模型"))
    assert doc_search.search_docs("问题").startswith("[错误]")
