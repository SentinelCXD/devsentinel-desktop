"""真正跨进程恢复与独立连接竞争，核对目标存储而非仅核对图状态。"""

import pytest

pytest.importorskip("langgraph")
pytest.importorskip("langgraph.checkpoint.sqlite")
pytest.importorskip("jsonschema")

from experiments.run_ticket_recovery import create_ticket, run_case, run_concurrent, setup_store


@pytest.mark.parametrize("mode,count", [("naive", 2), ("atomic", 1)])
def test_written_ticket_before_node_commit_survives_and_retry_is_observable(tmp_path, mode, count):
    result = run_case(tmp_path / mode, mode)
    assert all(result["checks"].values()), result
    assert result["attempts"] == 2
    assert result["ticket_count"] == count


def test_two_processes_get_same_ticket_for_same_action(tmp_path):
    result = run_concurrent(tmp_path / "concurrent")
    assert all(result["checks"].values()), result


def test_action_cannot_be_rebound_to_different_content(tmp_path):
    path = tmp_path / "tickets.sqlite"
    setup_store(path, True)
    original = create_ticket(path, "same-action", "原工单", True)
    with pytest.raises(ValueError, match="不能改绑"):
        create_ticket(path, "same-action", "另一份工单", True)
    replay = create_ticket(path, "same-action", "原工单", True)
    assert replay["ticket_id"] == original["ticket_id"]
    assert replay["created"] is False
