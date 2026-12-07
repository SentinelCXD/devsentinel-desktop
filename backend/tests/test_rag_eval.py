"""区分计分、格式化损失和 UI 展示损失，不依赖数据库或真实模型。"""

import hashlib
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from rag.eval_recall import evaluate_hits, validate_dataset
from rag.store import read_corpus


@pytest.fixture(autouse=True)
def fake_provider_configuration(monkeypatch):
    """工具包入口会创建客户端；格式化测试只给假配置，绝不请求模型。"""
    monkeypatch.setenv("LLM_API_KEY", "unit-test-no-network")


def make_hit(citation, content, context=""):
    doc_id, chunk_id = citation.split("#")
    return {
        "citation": citation, "doc_id": doc_id, "chunk_id": chunk_id,
        "source_path": f"corpus/{doc_id}.md", "section": "证据",
        "kind": "scenario", "review_status": "draft_pending_human_review",
        "context": context, "content": content, "similarity": 0.8,
    }


def make_item(gold, requirements):
    return {"id": "Q01", "query": "查询", "gold_chunks": gold,
            "evidence_requirements": requirements}


def requirement(identifier, citation, anchor):
    return {"id": identifier, "description": identifier,
            "supports": [{"citation": citation, "anchors": [anchor]}]}


def test_duplicate_relevant_chunks_differ_from_complete_evidence():
    item = make_item(["a#H1", "a#H2", "a#H3", "a#H4"], [
        requirement("机制", "a#H1", "机制"), requirement("限制", "a#H2", "限制"),
    ])
    row = evaluate_hits(item, [make_hit("a#H1", "机制"), make_hit("a#H2", "限制"),
                               make_hit("x#H1", "不相关")])
    assert row["recall_at_1"] == 0.25
    assert row["recall_at_3"] == 0.5
    assert row["recall_at_3_ceiling"] == 0.75
    assert row["all_evidence_covered"] == {"raw": True, "tool": True, "ui": True}


@pytest.mark.parametrize("padding, truncated", [(610, False), (910, True)])
def test_excerpt_preserves_tail_evidence_without_changing_recall(padding, truncated):
    item = make_item(["a#H1"], [requirement("边界", "a#H1", "末尾证据")])
    row = evaluate_hits(item, [make_hit("a#H1", "甲" * padding + "末尾证据")])
    assert row["recall_at_3"] == 1.0
    assert row["all_evidence_covered"] == {"raw": True, "tool": True, "ui": True}
    assert ("正文被截断" in row["tool_text"]) is truncated
    assert row["body_truncated_chunks"] == (["a#H1"] if truncated else [])


def test_excerpt_loss_still_shows_as_coverage_failure():
    item = make_item(["a#H1"], [requirement("中间", "a#H1", "中间证据")])
    row = evaluate_hits(item, [make_hit("a#H1", "甲" * 1000 + "中间证据" + "乙" * 1000)])
    assert row["recall_at_3"] == 1.0
    assert row["all_evidence_covered"] == {"raw": True, "tool": False, "ui": False}


def test_ui_truncation_does_not_imply_model_tool_text_lost_evidence():
    item = make_item(["a#H3"], [requirement("第三块末尾", "a#H3", "末尾证据")])
    hits = [make_hit(f"a#H{index}", "甲" * 540 + ("末尾证据" if index == 3 else ""), "上下文" * 25)
            for index in (1, 2, 3)]
    row = evaluate_hits(item, hits)
    assert row["all_evidence_covered"] == {"raw": True, "tool": True, "ui": False}
    assert len(row["tool_text"]) > 2000
    assert len(row["ui_text"]) == 2000


@pytest.mark.parametrize("mistake", ["draft", "snapshot", "unknown", "anchor"])
def test_invalid_labels_stop_before_retrieval(mistake):
    item = make_item(["a#H1"], [requirement("机制", "a#H1", "机制")])
    dataset = {"review_status": "frozen_guided_development_v1", "snapshot_id": "snapshot",
               "queries": [item]}
    chunks = [SimpleNamespace(doc_id="a", chunk_id="H1", content="机制")]
    validate_dataset(dataset, "snapshot", chunks)
    if mistake == "draft":
        dataset["review_status"] = "pending_human_batch_review"
    elif mistake == "snapshot":
        dataset["snapshot_id"] = "old-snapshot"
    elif mistake == "unknown":
        item["gold_chunks"] = ["unknown#H1"]
    else:
        item["evidence_requirements"][0]["supports"][0]["anchors"] = ["不存在的证据"]
    with pytest.raises(ValueError):
        validate_dataset(dataset, "snapshot", chunks)


def test_versioned_labels_and_anchors_match_corpus_without_local_run_artifacts():
    root = Path(__file__).resolve().parents[1] / "rag"
    dataset = json.loads((root / "eval/queries-guided-v1.json").read_text())
    manifest, documents, snapshot = read_corpus(root)
    assert dataset["embedding"] == manifest["embedding"]
    assert len(dataset["queries"]) == 6
    sources = {item["id"]: (item["file"], text) for item, text in documents}
    chunks = []
    for entry in dataset["chunk_catalog"]:
        doc_id, chunk_id = entry["citation"].split("#")
        source_path, text = sources[doc_id]
        assert entry["source_path"] == source_path
        start, end = entry["char_start"], entry["char_end"]
        assert 0 <= start < end <= len(text)
        content = text[start:end]
        assert hashlib.sha256(content.encode()).hexdigest() == entry["content_sha256"]
        chunks.append(SimpleNamespace(doc_id=doc_id, chunk_id=chunk_id, content=content))
    assert len(chunks) == 36
    assert len({(chunk.doc_id, chunk.chunk_id) for chunk in chunks}) == len(chunks)
    validate_dataset(dataset, snapshot, chunks)
