"""从仓库随附的合成历史复现 Git 取证，避免依赖开发机上的独立工作区。"""

from pathlib import Path
import subprocess

import pytest


@pytest.fixture(scope="session")
def restored_repo(tmp_path_factory):
    bundle = Path(__file__).resolve().parents[1] / "fault_lab/fixtures/order-service.bundle"
    repo = tmp_path_factory.mktemp("fault-fixture") / "order-service"
    subprocess.run(["git", "clone", "--quiet", str(bundle), str(repo)], check=True)
    return repo


@pytest.fixture
def lab_git(restored_repo, monkeypatch):
    from services.agent import tools

    monkeypatch.setattr(tools, "REPO_DIR", restored_repo)
