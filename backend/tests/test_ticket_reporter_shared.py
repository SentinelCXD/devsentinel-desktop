"""验证一次引用自纠上限和失败后的人工决定边界。"""

import asyncio
from copy import deepcopy
import json
from pathlib import Path

import pytest

from experiments.ticket_reporter_lab.ticket_reporter import prepare_ticket, ticket_arguments


DATA = json.loads((Path(__file__).parents[1] / "experiments/ticket_reporter_lab/samples.json").read_text(encoding="utf-8"))
MISSING, COMPLETE = [case["result"] for case in DATA["cases"]]
CATALOG = DATA["evidence_catalog"]


def unknown_result():
    raw = deepcopy(COMPLETE)
    raw["evidence"][-1] = "E999"
    return raw


async def unexpected_correction(request):
    raise AssertionError("此输入不应调用自纠")


def test_complete_result_is_ready_without_correction():
    decision = asyncio.run(prepare_ticket(COMPLETE, CATALOG, unexpected_correction))
    assert decision.status == "ready_for_approval"
    assert decision.ticket.model_dump() == COMPLETE
    assert decision.correction_attempts == 0


def test_missing_evidence_requires_user_decision_and_cannot_enter_ticket_approval():
    decision = asyncio.run(prepare_ticket(MISSING, CATALOG, unexpected_correction))
    assert decision.status == "needs_user_decision"
    assert decision.ticket is None
    assert decision.correction_attempts == 0
    assert any("evidence" in issue for issue in decision.issues)
    with pytest.raises(ValueError, match="不能进入工单审批"):
        ticket_arguments(decision, CATALOG)


def test_unknown_id_is_corrected_once_using_existing_evidence_without_mutating_inputs():
    raw, catalog, requests = unknown_result(), deepcopy(CATALOG), []
    before = deepcopy((raw, catalog))

    async def correct(request):
        requests.append(deepcopy(request))
        return deepcopy(COMPLETE)

    decision = asyncio.run(prepare_ticket(raw, catalog, correct))
    assert decision.status == "ready_for_approval"
    assert decision.ticket.evidence == COMPLETE["evidence"]
    assert decision.correction_attempts == len(requests) == 1
    assert requests[0]["original_result"] == raw
    assert requests[0]["evidence_catalog"] == catalog
    assert any("E999" in issue for issue in requests[0]["issues"])
    assert (raw, catalog) == before


@pytest.mark.parametrize("failure", ["still_unknown", "invalid_shape", "exception"])
def test_failed_correction_stops_after_one_attempt_without_approvable_ticket(failure):
    calls = []

    async def correct(request):
        calls.append(deepcopy(request))
        if failure == "exception":
            raise RuntimeError("脚本化的模型依赖故障")
        return {} if failure == "invalid_shape" else unknown_result()

    decision = asyncio.run(prepare_ticket(unknown_result(), CATALOG, correct))
    assert len(calls) == decision.correction_attempts == 1
    assert decision.status == "needs_user_decision"
    assert decision.ticket is None
    assert decision.issues
    with pytest.raises(ValueError, match="不能进入工单审批"):
        ticket_arguments(decision, CATALOG)


def test_corrector_cannot_make_up_evidence_by_mutating_its_copy_of_catalog():
    catalog = deepcopy(CATALOG)

    async def correct(request):
        request["evidence_catalog"].append({
            "evidence_id": "E999", "source": "编造的来源", "observation": "编造的正文",
        })
        return unknown_result()

    decision = asyncio.run(prepare_ticket(unknown_result(), catalog, correct))
    assert decision.status == "needs_user_decision"
    assert decision.ticket is None
    assert catalog == CATALOG


def test_approval_arguments_preserve_each_cited_original_observation():
    decision = asyncio.run(prepare_ticket(COMPLETE, CATALOG, unexpected_correction))
    args = ticket_arguments(decision, CATALOG)
    assert set(args) == {"title", "severity", "root_cause", "suggested_fix"}
    assert args["root_cause"].startswith(COMPLETE["root_cause"])
    for evidence in CATALOG:
        assert evidence["evidence_id"] in args["root_cause"]
        assert evidence["source"] in args["root_cause"]
        assert evidence["observation"] in args["root_cause"]
