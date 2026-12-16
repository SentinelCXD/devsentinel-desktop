"""证据原文不能支持根因时，Reporter不得产生可审批工单。"""

import asyncio
from copy import deepcopy
import json
from pathlib import Path

import pytest

from experiments.ticket_reporter_lab.semantic_reporter import prepare_reviewed_ticket
from experiments.ticket_reporter_lab.ticket_reporter import ticket_arguments


LAB = Path(__file__).parents[1] / "experiments/ticket_reporter_lab"
DATA = json.loads((LAB / "samples.json").read_text(encoding="utf-8"))
VARIANT = json.loads((LAB / "contradiction.json").read_text(encoding="utf-8"))
MISSING, COMPLETE = [case["result"] for case in DATA["cases"]]
CATALOG = DATA["evidence_catalog"]


async def unexpected_correction(request):
    raise AssertionError("此输入不应调用引用自纠")


def review_result(verdict, catalog, reason):
    return {"verdict": verdict, "reason": reason, "citations": [
        {"evidence_id": row["evidence_id"], "quote": row["observation"]} for row in catalog
    ]}


def test_supported_review_is_called_with_actual_candidate_and_selected_evidence():
    calls = []

    async def review(request):
        calls.append(deepcopy(request))
        return review_result("supported", CATALOG, "合成日志、运行配置与单变量复测相互对应。")

    decision = asyncio.run(prepare_reviewed_ticket(COMPLETE, CATALOG, unexpected_correction, review))
    assert decision.status == "ready_for_approval"
    assert len(calls) == 1
    assert calls[0]["candidate"] == COMPLETE
    assert calls[0]["evidence"] == CATALOG


@pytest.mark.parametrize("verdict", ["contradicted", "insufficient"])
def test_existing_id_cannot_override_review_saying_evidence_does_not_support_root(verdict):
    calls = []

    async def review(request):
        calls.append(request)
        return review_result(verdict, VARIANT["evidence_catalog"], "E1 无法证明工单中的 POOL_MAX=1 及排队超时。")

    decision = asyncio.run(prepare_reviewed_ticket(
        VARIANT["input"], VARIANT["evidence_catalog"], unexpected_correction, review,
    ))
    assert len(calls) == 1
    assert decision.status == "needs_user_decision"
    assert decision.ticket is None
    assert any("E1" in issue for issue in decision.issues)
    with pytest.raises(ValueError, match="不能进入工单审批"):
        ticket_arguments(decision, VARIANT["evidence_catalog"])


@pytest.mark.parametrize("failure", ["exception", "invalid_shape", "unknown_id", "invented_quote", "empty_citations"])
def test_review_failure_or_untraceable_citation_cannot_produce_approvable_ticket(failure):
    async def review(request):
        if failure == "exception":
            raise RuntimeError("脚本化复核依赖故障")
        result = review_result("supported", CATALOG, "脚本化审查结果")
        if failure == "invalid_shape":
            return {"verdict": "supported"}
        if failure == "unknown_id":
            result["citations"][0]["evidence_id"] = "E999"
        if failure == "invented_quote":
            result["citations"][0]["quote"] = "原文中没有的运行结果"
        if failure == "empty_citations":
            result["citations"] = []
        return result

    decision = asyncio.run(prepare_reviewed_ticket(COMPLETE, CATALOG, unexpected_correction, review))
    assert decision.status == "needs_user_decision"
    assert decision.ticket is None
    assert decision.issues


def test_structurally_missing_result_does_not_call_review():
    async def review(request):
        raise AssertionError("结构缺失应直接给出缺口")

    decision = asyncio.run(prepare_reviewed_ticket(MISSING, CATALOG, unexpected_correction, review))
    assert decision.status == "needs_user_decision"
    assert decision.correction_attempts == 0


def test_review_checks_corrected_candidate_without_revisiting_investigation_tools():
    raw, calls = deepcopy(COMPLETE), []
    raw["evidence"][-1] = "E999"

    async def correct(request):
        calls.append("correct")
        return deepcopy(COMPLETE)

    async def review(request):
        calls.append("review")
        assert request["candidate"] == COMPLETE
        return review_result("supported", CATALOG, "已有合成证据支持修正后的引用与根因。")

    decision = asyncio.run(prepare_reviewed_ticket(raw, CATALOG, correct, review))
    assert calls == ["correct", "review"]
    assert decision.status == "ready_for_approval"
    assert decision.correction_attempts == 1
