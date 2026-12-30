"""单文件来源授权与 read_authorized_log 的契约测试。"""

import pytest

from services.agent import tools
from services.agent.registry import call_tool, tool_level
from services.agent.source_store import (
    MAX_SOURCE_BYTES,
    MAX_SOURCE_LINES,
    get_source,
    register_sources,
    source_scope,
)


def test_register_source_reuses_same_content_and_returns_metadata(tmp_path, monkeypatch):
    monkeypatch.setenv("DEVSENTINEL_DATA_DIR", str(tmp_path))

    first = register_sources("INV-a", [{"name": "orders.log", "content": "line 1\nline 2\n"}])
    second = register_sources("INV-a", [{"name": "orders.log", "content": "line 1\nline 2\n"}])

    assert first == second
    assert first[0]["source_id"].startswith("S-")
    assert first[0]["name"] == "orders.log"
    assert first[0]["lines"] == 2
    assert len(first[0]["sha256"]) == 64


def test_source_scope_rejects_foreign_source(tmp_path, monkeypatch):
    monkeypatch.setenv("DEVSENTINEL_DATA_DIR", str(tmp_path))
    own = register_sources("INV-a", [{"name": "a.log", "content": "a"}])[0]
    foreign = register_sources("INV-b", [{"name": "b.log", "content": "b"}])[0]

    with source_scope([own["source_id"]]):
        assert get_source(own["source_id"])["name"] == "a.log"
        assert get_source(foreign["source_id"]) is None


@pytest.mark.parametrize(
    ("content", "message"),
    [
        ("x" * (MAX_SOURCE_BYTES + 1), "不能超过"),
        ("\n".join(["x"] * (MAX_SOURCE_LINES + 1)), "不能超过"),
        ("bad\x00content", "NUL"),
    ],
)
def test_source_limits_are_rejected(tmp_path, monkeypatch, content, message):
    monkeypatch.setenv("DEVSENTINEL_DATA_DIR", str(tmp_path))

    with pytest.raises(ValueError, match=message):
        register_sources("INV-a", [{"name": "bad.log", "content": content}])


def test_authorized_log_keeps_source_id_sha_and_original_line_numbers(tmp_path, monkeypatch):
    monkeypatch.setenv("DEVSENTINEL_DATA_DIR", str(tmp_path))
    source = register_sources(
        "INV-a",
        [{"name": "orders.log", "content": "before\nERROR timeout\nafter\n"}],
    )[0]

    with source_scope([source["source_id"]]):
        output = tools.read_authorized_log(source["source_id"], ["timeout"])

    assert f"来源 ID: {source['source_id']}" in output
    assert "文件: orders.log" in output
    assert f"SHA-256: {source['sha256']}" in output
    assert "     2: ERROR timeout" in output
    assert "     1: before" in output


def test_authorized_log_and_legacy_log_cannot_cross_scope(tmp_path, monkeypatch):
    monkeypatch.setenv("DEVSENTINEL_DATA_DIR", str(tmp_path))
    source = register_sources("INV-a", [{"name": "orders.log", "content": "ERROR x"}])[0]

    assert tools.read_authorized_log(source["source_id"], ["ERROR"]).startswith("[错误]")
    with source_scope([source["source_id"]]):
        assert tools.read_log(keywords=["ERROR"]).startswith("[错误]")
        output = call_tool(
            "read_authorized_log",
            {"source_id": source["source_id"], "keywords": ["ERROR"]},
        )
    assert output.startswith("[来源 ID:")
    assert tool_level("read_authorized_log") == "read"
