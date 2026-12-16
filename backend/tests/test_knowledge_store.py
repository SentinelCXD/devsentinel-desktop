import sqlite3

import pytest

from services.agent.evidence_store import EvidenceStore
from services.agent.memory_store import MemoryStore, RevisionConflict
from services.agent.storage import connect


@pytest.fixture
def stores(monkeypatch, tmp_path):
    monkeypatch.setenv("DEVSENTINEL_DATA_DIR", str(tmp_path))
    evidence = EvidenceStore()
    evidence.start("A", "run-A", "orders 504")
    evidence.start("B", "run-B", "orders 504")
    return evidence, MemoryStore()


def payload(evidence):
    return {"service": "orders", "symptom": "504 timeout", "root_cause": "连接池上限过小",
            "applicability": "同运行生效配置与同负载复测", "confirmed_by": "测试署名",
            "reason": "现场复核后明确确认", "evidence": [evidence]}


def test_evidence_immutable_scoped_and_survives_new_store(stores):
    evidence, _ = stores
    row = evidence.capture("run-A", "tool-1", "read_log", {}, "borrowed=500 returned=500")
    assert evidence.capture("run-A", "tool-1", "read_log", {}, row["observation"]) == row
    assert EvidenceStore().get("A", row["evidence_id"]) == row
    assert evidence.get("B", row["evidence_id"]) is None
    with pytest.raises(ValueError, match="改绑"):
        evidence.capture("run-A", "tool-1", "read_log", {}, "其他内容")


def test_archive_deduplicates_correction_and_withdrawal_preserve_versions(stores):
    evidence, memory = stores
    source = evidence.capture("run-A", "t", "read_log", {}, "observed pool=1; retest timeout=0")
    data = payload(source)
    first = memory.save("A", data, 0)
    assert memory.save("A", data, 0) == first
    assert memory.recall("orders 504", "B")[0]["case_id"] == first["case_id"]
    assert memory.recall("orders 504", "A") == []
    changed = {**data, "root_cause": "更正后的根因", "reason": "补充证据"}
    with pytest.raises(RevisionConflict):
        memory.save("A", changed, 0)
    second = memory.save("A", changed, 1)
    third = memory.retract(first["case_id"], 2, "测试署名", "证据关联有误")
    assert (second["revision"], third["revision"], third["status"]) == (2, 3, "retracted")
    assert len(memory.cases()) == 1
    assert [r["revision"] for r in memory.revisions(first["case_id"])] == [1, 2, 3]
    assert memory.recall("orders 504", "B") == []


def test_revision_snapshot_failure_rolls_back_current_case(stores):
    evidence, memory = stores
    data = payload(evidence.capture("run-A", "t", "read_log", {}, "source"))
    first = memory.save("A", data, 0)
    with connect() as db:
        db.execute("""CREATE TRIGGER reject_snapshot BEFORE INSERT ON historical_case_revisions
                      WHEN NEW.revision=2 BEGIN SELECT RAISE(ABORT, 'broken snapshot'); END""")
    with pytest.raises(sqlite3.IntegrityError, match="broken snapshot"):
        memory.retract(first["case_id"], 1, "署名", "撤回")
    assert memory.current("A") == first
    assert len(memory.revisions(first["case_id"])) == 1


def test_usage_keeps_unknown_calls_instead_of_counting_them_as_free(stores):
    evidence, _ = stores
    evidence.record_usage("run-A", "q1", "parent", {"total_tokens": 123}, 0.1)
    evidence.record_usage("run-A", "q2", "investigator", {}, 0.2, "TimeoutError")
    usage = EvidenceStore().usage("run-A")
    assert usage["known_total_tokens"] == 123
    assert usage["total_tokens"] is None and not usage["usage_complete"]
    assert usage["sdk_requests"] == 2
