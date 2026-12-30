"""RCA 报告只投影已保存资料，并严格标出未确认状态。"""

import json
import sqlite3
from uuid import uuid4

import pytest

from services.agent.evidence_store import EvidenceStore
from services.agent.memory_store import MemoryStore
from services.agent.rca import (
    build_rca_report,
    extract_evidence_ids,
    validate_evidence_ids,
)
from services.agent.storage import connect


def _seed(tmp_path, monkeypatch):
    monkeypatch.setenv("DEVSENTINEL_DATA_DIR", str(tmp_path))
    investigation_id, run_id = str(uuid4()), str(uuid4())
    store = EvidenceStore()
    store.start(investigation_id, run_id, "orders 503")
    evidence = store.capture(run_id, "call-1", "read_log", {"keywords": ["timeout"]},
                             "2026-12-30 14:05:01 ERROR connection timeout")
    with connect() as db:
        db.execute("""CREATE TABLE IF NOT EXISTS investigation_turns (
            sequence INTEGER PRIMARY KEY, investigation_id TEXT NOT NULL, turn_id TEXT NOT NULL,
            messages TEXT NOT NULL, UNIQUE (investigation_id, turn_id)
        )""")
        db.execute(
            "INSERT INTO investigation_turns(investigation_id, turn_id, messages) VALUES (?, ?, ?)",
            (investigation_id, run_id, json.dumps([
                {"role": "user", "content": "orders 503"},
                {"role": "assistant", "content": f"连接超时是候选原因，依据 {evidence['evidence_id']}。"},
            ], ensure_ascii=False)),
        )
    return investigation_id, run_id, evidence


def test_extract_and_validate_evidence_ids():
    assert extract_evidence_ids("见 E-one、E-one 和 E-two") == ["E-one", "E-two"]
    validate_evidence_ids(["E-one"], {"E-one", "E-two"})
    with pytest.raises(ValueError, match="不存在"):
        validate_evidence_ids(["E-missing"], {"E-one"})


def test_unconfirmed_report_preserves_candidate_and_real_citation(tmp_path, monkeypatch):
    investigation_id, run_id, evidence = _seed(tmp_path, monkeypatch)

    report = build_rca_report(investigation_id, run_id)

    assert report.status == "unconfirmed"
    assert report.run_id == run_id
    assert report.citation_status == "valid"
    assert report.invalid_evidence_ids == []
    assert report.assertions[-1].status == "candidate"
    assert report.assertions[-1].evidence_ids == [evidence["evidence_id"]]
    assert any("尚未经过用户明确确认" in gap for gap in report.gaps)


def test_invalid_model_citation_is_visible_and_never_becomes_evidence(tmp_path, monkeypatch):
    investigation_id, run_id, _ = _seed(tmp_path, monkeypatch)
    with connect() as db:
        row = db.execute(
            "SELECT messages FROM investigation_turns WHERE investigation_id=?",
            (investigation_id,),
        ).fetchone()
        messages = json.loads(row[0])
        messages[-1]["content"] = "结论请看 E-missing。"
        db.execute(
            "UPDATE investigation_turns SET messages=? WHERE investigation_id=?",
            (json.dumps(messages, ensure_ascii=False), investigation_id),
        )

    report = build_rca_report(investigation_id, run_id)

    assert report.citation_status == "invalid"
    assert report.invalid_evidence_ids == ["E-missing"]
    assert "E-missing" in "\n".join(report.gaps)
    assert all("E-missing" not in item.evidence_ids for item in report.assertions)
    assert len(report.evidence) == 1


def test_older_run_report_does_not_include_later_evidence(tmp_path, monkeypatch):
    investigation_id, older_run, older_evidence = _seed(tmp_path, monkeypatch)
    store = EvidenceStore()
    newer_run = str(uuid4())
    store.start(investigation_id, newer_run, "补查发布")
    newer_evidence = store.capture(newer_run, "call-2", "git_log", {},
                                   "newer-release-marker")

    report = build_rca_report(investigation_id, older_run)

    assert report.run_id == older_run
    assert [item.evidence_id for item in report.evidence] == [older_evidence["evidence_id"]]
    assert newer_evidence["evidence_id"] not in {
        evidence_id for assertion in report.assertions for evidence_id in assertion.evidence_ids
    }


def test_confirmed_and_retracted_status_comes_from_explicit_case_action(tmp_path, monkeypatch):
    investigation_id, run_id, evidence = _seed(tmp_path, monkeypatch)
    store = MemoryStore()
    saved = store.save(investigation_id, {
        "service": "orders",
        "symptom": "503",
        "root_cause": "连接池耗尽",
        "applicability": "同版本同负载",
        "confirmed_by": "测试用户",
        "reason": "复测完成",
        "confirmation_run_id": run_id,
        "evidence": [evidence],
    }, 0)

    confirmed = build_rca_report(investigation_id, run_id)
    assert confirmed.status == "confirmed"
    assert confirmed.summary == "连接池耗尽"
    assert confirmed.assertions[-1].status == "confirmed"

    store.retract(saved["case_id"], 1, "测试用户", "复核发现条件变化")
    retracted = build_rca_report(investigation_id, run_id)
    assert retracted.status == "retracted"
    assert retracted.assertions[-1].status == "contradicted"
