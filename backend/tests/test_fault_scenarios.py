"""场景材料必须能从主仓库携带的Git历史恢复，避免依赖作者本机靶场。"""

import shutil
import subprocess

import pytest

from experiments.check_fault_scenarios import LAB, check
from services.agent import tools


@pytest.fixture(scope="module")
def restored_repo(tmp_path_factory):
    repo = tmp_path_factory.mktemp("fault-fixture") / "order-service"
    subprocess.run(["git", "clone", "--quiet", str(LAB / "fixtures/order-service.bundle"), str(repo)], check=True)
    return repo


@pytest.fixture(scope="module")
def replay_result(restored_repo):
    return check(repo=restored_repo)


@pytest.mark.parametrize("number", range(8))
def test_each_scenario_replays_from_restored_history(replay_result, number):
    assert replay_result["scenario_count"] == 8
    row = replay_result["scenarios"][number]
    assert row["passed"], row
    assert len(row["source_sha256"]) == 64


@pytest.mark.parametrize("stem,query,commit", [
    ("07-inventory-timeout", "REQUEST_TIMEOUT_SECONDS", "7f5ea33"),
    ("08-stale-price-cache", "TTL", "10ffdda"),
])
def test_agent_tools_can_retrieve_new_log_code_and_diff(restored_repo, monkeypatch, stem, query, commit):
    monkeypatch.setattr(tools, "REPO_DIR", restored_repo)
    monkeypatch.setattr(tools, "CODE_DIR", restored_repo / "src")
    log = tools.read_log(service=stem)
    code = tools.search_code(query)
    diff = tools.git_show(commit)
    assert f"来源: {stem}.log" in log and "synthetic" in log
    assert query in code and "处命中" in code
    assert commit in diff and query in diff and "diff --git" in diff


def test_missing_material_is_not_reported_as_passed(restored_repo, tmp_path):
    for name in ("scenarios", "logs"):
        shutil.copytree(LAB / name, tmp_path / name)
    (tmp_path / "logs/07-inventory-timeout.log").unlink()
    result = check(lab=tmp_path, repo=restored_repo)
    assert not result["passed"]
    assert not next(row for row in result["scenarios"] if row["scenario"].startswith("07-"))["passed"]


def test_missing_scenario_is_not_silently_omitted(restored_repo, tmp_path):
    for name in ("scenarios", "logs"):
        shutil.copytree(LAB / name, tmp_path / name)
    (tmp_path / "scenarios/07-inventory-timeout.yaml").unlink()
    result = check(lab=tmp_path, repo=restored_repo)
    assert result["scenario_count"] == 7 and not result["catalog_complete"]
    assert not result["passed"]


@pytest.mark.parametrize("field", ["log", "root_cause", "fault_commit"])
def test_changed_log_or_missing_answer_fails_acceptance(restored_repo, tmp_path, field):
    for name in ("scenarios", "logs"):
        shutil.copytree(LAB / name, tmp_path / name)
    if field == "log":
        path = tmp_path / "logs/07-inventory-timeout.log"
        path.write_text(path.read_text().replace("timeout_ms=50 ", "timeout_ms=500 "))
    else:
        path = tmp_path / "scenarios/07-inventory-timeout.yaml"
        path.write_text("\n".join(line for line in path.read_text().splitlines() if not line.startswith(f"{field}:")) + "\n")
    result = check(lab=tmp_path, repo=restored_repo)
    assert not result["passed"]
    row = next(row for row in result["scenarios"] if row["scenario"].startswith("07-"))
    assert not row["passed"], row
