import asyncio

from experiments.run_ticket_reporter import run


def test_shared_reporter_keeps_wait_reject_accept_side_effects_separate(tmp_path):
    result = asyncio.run(run(tmp_path / "reporter"))
    assert result["passed"], result["checks"]
    assert result["real_model_requests"] == 0
    assert len(list((tmp_path / "reporter").rglob("*.md"))) == 1
    approved = result["cases"][1]["approval_cases"]["approved"]
    rejected = result["cases"][1]["approval_cases"]["rejected"]
    assert approved["snapshots"][1]["consumer_is_waiting"]
    assert approved["snapshots"][-1]["tool_executions"] == 1
    assert rejected["snapshots"][-1]["tool_executions"] == 0
