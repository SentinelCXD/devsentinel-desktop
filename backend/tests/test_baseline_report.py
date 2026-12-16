import json

import pytest

from eval import run_baseline


@pytest.mark.parametrize("count", [8, 15])
def test_report_uses_scenario_count_and_marks_missing_runs(tmp_path, monkeypatch, count):
    scenarios, run = tmp_path / "scenarios", tmp_path / "run"
    scenarios.mkdir()
    run.mkdir()
    for number in range(count):
        (scenarios / f"{number:02}.yaml").write_text('fault_commit: "abcdef0"\nlog_file: "logs/sample.log"\n')
    (run / "00.answer.md").write_text("根因候选见 abcdef0")
    (run / "00.jsonl").write_text(json.dumps({"type": "tool_result", "result": "sample.log"}))
    (run / "summary.json").write_text("[]")
    monkeypatch.setattr(run_baseline, "SCENARIO_DIR", scenarios)
    run_baseline.build_report(run)
    report = (run / "report.md").read_text()
    assert f"1/{count}（已有结果 1/{count}" in report
    assert report.count("⚪ 无数据") == count - 1


def test_missing_commit_never_counts_as_a_hit(tmp_path, monkeypatch):
    scenarios = tmp_path / "scenarios"
    scenarios.mkdir()
    (scenarios / "case.yaml").write_text('log_file: "logs/sample.log"\n')
    (tmp_path / "case.answer.md").write_text("任意答案")
    (tmp_path / "case.jsonl").write_text("")
    (tmp_path / "summary.json").write_text("[]")
    monkeypatch.setattr(run_baseline, "SCENARIO_DIR", scenarios)
    run_baseline.build_report(tmp_path)
    assert "0/1（已有结果 1/1" in (tmp_path / "report.md").read_text()
