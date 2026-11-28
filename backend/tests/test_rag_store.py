"""用短文本检查分块是否丢字、丢标签或误判证据覆盖，不依赖模型和数据库。"""

import json

import pytest

from rag.store import check_evidence, read_corpus, split_document


ITEM = {"id": "example", "file": "corpus/example.md", "kind": "synthetic_distractor"}


def test_paragraph_split_preserves_exact_source_and_synthetic_context():
    text = "# 示例\n\n合成教学案例。\n\n## 证据\n\n" + ("甲" * 20 + "\n\n") * 3
    chunks = split_document(ITEM, text, "draft_pending_human_review", lambda value: len(value) <= 60)

    assert len(chunks) > 1
    assert "".join(chunk.content for chunk in chunks) == text[text.index("## 证据"):]
    assert chunks[0].char_start == text.index("## 证据")
    assert chunks[-1].char_end == len(text)
    for chunk in chunks:
        assert text[chunk.char_start:chunk.char_end] == chunk.content
        assert "合成教学案例" in chunk.embedding_text
        assert chunk.kind == "synthetic_distractor"
        assert chunk.review_status == "draft_pending_human_review"
        assert len(chunk.embedding_text) <= 60
    assert all(left.char_end == right.char_start for left, right in zip(chunks, chunks[1:]))


def test_unsplittable_paragraph_fails_instead_of_silently_truncating():
    text = "# 示例\n\n## 证据\n\n" + "甲" * 100
    with pytest.raises(ValueError, match="单段超长"):
        split_document(ITEM, text, "draft_pending_human_review", lambda value: len(value) <= 40)


def test_snapshot_changes_with_source_and_model_revision(tmp_path):
    corpus = tmp_path / "corpus"
    corpus.mkdir()
    source = corpus / "example.md"
    source.write_text("# 示例\n\n## 证据\n\n原证据", encoding="utf-8")
    manifest = {"documents": [ITEM], "embedding": {"revision": "a" * 40}}
    manifest_file = tmp_path / "manifest.json"
    manifest_file.write_text(json.dumps(manifest), encoding="utf-8")
    original = read_corpus(tmp_path)[2]
    assert read_corpus(tmp_path)[2] == original

    source.write_text("# 示例\n\n## 证据\n\n新证据", encoding="utf-8")
    changed_source = read_corpus(tmp_path)[2]
    assert changed_source != original

    manifest["embedding"]["revision"] = "b" * 40
    manifest_file.write_text(json.dumps(manifest), encoding="utf-8")
    assert read_corpus(tmp_path)[2] != changed_source


def test_evidence_requires_both_source_spans_in_the_correct_document():
    source = "提交 `783f100` 参数与机制。提交说明只有标题。\n专用日志为 11/08，缺部署映射。不要混入其他日志。"
    documents = [({"id": "pool-exhausted"}, source)]
    mechanism_end = source.index("提交说明只有")
    limit_start = source.index("专用日志为 11/08")
    limit_end = source.index("不要混入")
    hits = [{
        "doc_id": "pool-exhausted", "citation": "pool-exhausted#H2",
        "char_start": 0, "char_end": mechanism_end,
    }]
    checks = check_evidence(documents, hits)
    assert checks[0]["covered_by"] == ["pool-exhausted#H2"]
    assert checks[1]["covered_by"] == []

    limit = {
        "doc_id": "another-document", "citation": "another-document#H3",
        "char_start": limit_start, "char_end": limit_end,
    }
    assert check_evidence(documents, hits + [limit])[1]["covered_by"] == []
    limit.update(doc_id="pool-exhausted", citation="pool-exhausted#H3")
    assert all(check["covered_by"] for check in check_evidence(documents, hits + [limit]))
    limit["char_end"] -= 1
    assert check_evidence(documents, hits + [limit])[1]["covered_by"] == []
