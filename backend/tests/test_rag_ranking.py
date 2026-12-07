"""用不同根因的短语料核对关键词补充、名次融合和分片补查。"""

from types import SimpleNamespace
import math

from rag.ranking import bm25, rrf, terms
from rag import store


def chunk(identifier, body):
    doc, part = identifier.split("#")
    return store.Chunk(doc, part, "corpus/" + doc + ".md", "scenario", "draft", "主题", "证据", 0, len(body), body)


def test_identifier_and_chinese_terms_are_searchable():
    assert "pool_max" in terms("POOL_MAX 与连接超时")
    assert "连接" in terms("POOL_MAX 与连接超时")
    ranking = bm25("POOL_MAX", {"pool": "POOL_MAX=1", "upload": "upload 503 timeout"}, 3)
    assert [key for key, _ in ranking] == ["pool"]
    assert bm25("unknown", {"pool": "POOL_MAX"}, 3) == []


def test_rrf_adds_cross_route_contributions_and_handles_ties():
    ranked = rrf([["a", "b", "c"], ["c", "a"]], 3)
    assert math.isclose(dict(ranked)["c"], 1 / 63 + 1 / 61)
    assert rrf([["a"], ["b"]], 2)[0][0] == "a"


def test_hybrid_can_recover_exact_identifier_missing_from_vector_pool(monkeypatch):
    chunks = [chunk("pool#H2", "POOL_MAX 获取连接"), chunk("upload#H2", "上传 503")]
    monkeypatch.setattr(store, "retrieve", lambda *args: [{**store.asdict(chunks[1]),
                        "citation": "upload#H2", "similarity": 0.8}])
    hits = store.retrieve_hybrid({}, "snapshot", None, chunks, "POOL_MAX", 2)
    found = next(hit for hit in hits if hit["citation"] == "pool#H2")
    assert found["keyword_rank"] == 1
    assert found["vector_rank"] is None and found["similarity"] is None


def test_exact_citation_returns_real_body_and_related_is_only_a_hint(monkeypatch):
    chunks = [chunk("zero#H2.p1", "公式"), chunk("zero#H2.p2", "历史参数未记录")]
    def forbidden(*args):
        raise AssertionError("精确补查不应再走相似搜索")
    monkeypatch.setattr(store, "retrieve", forbidden)
    first = store.retrieve_hybrid({}, "s", None, chunks, "zero#H2.p1", 3)[0]
    assert first["related_citations"] == ["zero#H2.p2"]
    assert "历史参数" not in first["content"]
    second = store.retrieve_hybrid({}, "s", None, chunks, "补查 zero#H2.p2", 3)[0]
    assert second["content"] == "历史参数未记录"
    assert store.retrieve_hybrid({}, "s", None, chunks, "missing#H1", 3) == []


def test_prepare_reuses_model_but_invalidates_changed_corpus(monkeypatch):
    item = {"id": "demo", "file": "demo.md", "kind": "scenario"}
    manifest = {"embedding": {"model": "fake", "revision": "a"}, "status": "draft"}
    state = ["old", "# D\n\n## 证据\n\n原文"]
    monkeypatch.setattr(store, "read_corpus", lambda: (manifest, [(item, state[1])], state[0]))
    monkeypatch.setattr(store, "_PREPARED", None)
    monkeypatch.setattr(store, "_MODEL_CACHE", {})
    loads = []
    def load(_):
        loads.append(1)
        return SimpleNamespace(max_seq_length=1000, tokenizer=lambda text, **kwargs: {"input_ids": list(text)})
    monkeypatch.setattr(store, "load_model", load)
    first = store.prepare()
    assert store.prepare() is first
    state[:] = ["new", "# D\n\n## 证据\n\n新证据"]
    second = store.prepare()
    assert loads == [1]
    assert second[2] == "new" and "新证据" in second[-1][0].content
