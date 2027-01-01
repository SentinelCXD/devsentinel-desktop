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


@pytest.fixture
def event_source(tmp_path, monkeypatch):
    monkeypatch.setenv("DEVSENTINEL_DATA_DIR", str(tmp_path))
    lines = [
        '{"timestamp":"2026-12-16T04:00:59.999Z","request_id":"r1","trace_id":"t1"}',
        '{"@timestamp":"2026-12-16T12:01:00+08:00","requestId":"r1","traceId":"t1"}',
        '2026-12-16T04:01:59.001Z service=orders request_id=r10 trace_id=t10',
        'ts=2026-12-16T04:02:00Z service=orders request_id=r1 trace_id=t2',
        '2026-12-16T04:02:00.001Z service=orders request_id=r1 trace_id=t1',
        '2026-12-16 04:01:00 request_id=r1 trace_id=t1',
        '2026-12-16T04:01:01Z message="request_id=r1 trace_id=t1"',
        '2026-12-16T04:01:01Z request_id=R1 trace_id=T1',
        'no timestamp',
    ]
    source = register_sources("INV", [{"name": "access.jsonl", "content": "\n".join(lines)}])[0]
    with source_scope([source["source_id"]]):
        yield {"source_id": source["source_id"], "start": "2026-12-16T04:01:00Z",
               "end": "2026-12-16T12:02:00+08:00"}


def test_utc_and_exact_id_filters_run_before_keyword_search_context_and_truncation(event_source):
    both = call_tool("read_authorized_log", event_source | {"request_id": "r1", "trace_id": "t1", "max_lines": 1})
    assert len(both.splitlines()) == 2 and "     2: " in both and "已截断" not in both
    one = call_tool("read_authorized_log", event_source | {"request_id": "r1", "keywords": ["orders"]})
    assert [int(row.split(":")[0]) for row in one.splitlines()[1:]] == [2, 4]
    trace = call_tool("read_authorized_log", event_source | {"trace_id": "t10"})
    assert len(trace.splitlines()) == 2 and "     3: " in trace
    assert call_tool("read_authorized_log", event_source | {"trace_id": "t"}).startswith("[未命中]")
    clock = tools.read_authorized_log(event_source["source_id"], start="12:01", end="12:01")
    assert "     2: " in clock and "     6: " not in clock and "no timestamp" in clock


@pytest.mark.parametrize("bad", [
    {"start": "04:00"}, {"end": "2026-12-16T04:00:59.999Z"}, {"end": "not-a-time"},
    {"trace_id": "\n1: bad"}, {"request_id": "x" * 201}, {"max_lines": 0},
])
def test_bad_window_or_ids_are_observations(event_source, bad):
    assert tools.read_authorized_log(**(event_source | bad)).startswith("[错误]")
    assert call_tool("read_authorized_log", event_source | bad).startswith("[错误]")


def test_large_log_filters_whole_fields_before_clipping_the_response(tmp_path, monkeypatch):
    monkeypatch.setenv("DEVSENTINEL_DATA_DIR", str(tmp_path))
    lines = [
        '2026-12-16T04:00:00Z message="' + "x" * 1_000_000 + ' request_id=r1"',
        r'2026-12-16T04:01:00Z request_id=r\1',
        '2026-12-16T04:02:00Z request_id=r"1"',
        *['2026-12-16T04:03:00Z request_id=r10'] * 5000,
        '2026-12-16T04:04:00Z request_id="r1" trace_id=t2 message="quote: \\"ok\\""',
    ]
    source = register_sources("INV", [{"name": "logs.txt", "content": "\n".join(lines)}])[0]
    with source_scope([source["source_id"]]):
        result = tools.read_authorized_log(source["source_id"], request_id="r1")
        assert len(result.splitlines()) == 2 and "5004: " in result and "trace_id=t2" in result
        assert "已截断" in tools.read_authorized_log(source["source_id"])
        assert tools.read_authorized_log(source["source_id"], start="15:00", end="14:00").startswith("[错误]")
