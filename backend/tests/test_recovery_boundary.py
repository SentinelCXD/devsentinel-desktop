"""用两个新进程验证持久化进度，而非在同一进程假装重启。"""

import pytest

pytest.importorskip("langgraph")
pytest.importorskip("jsonschema")
pytest.importorskip("langgraph.checkpoint.sqlite")

from experiments.run_recovery_boundary import run_case


@pytest.mark.parametrize("mode,expected_calls", [("before_commit", 2), ("after_commit", 1)])
def test_cross_process_checkpoint_does_not_imply_tool_exactly_once(tmp_path, mode, expected_calls):
    result = run_case(tmp_path / mode, mode)
    assert all(result["checks"].values()), result
    assert result["tool_body_executions"] == expected_calls
