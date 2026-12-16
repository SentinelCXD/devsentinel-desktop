"""用合成候选和脚本审查复验Reporter到既有工单审批的边界。"""

import argparse
import asyncio
from copy import deepcopy
from dataclasses import asdict
import json
from pathlib import Path

from pytest import MonkeyPatch

from experiments.ticket_reporter_lab.approval_probe import approval_case
from experiments.ticket_reporter_lab.semantic_reporter import prepare_reviewed_ticket
from experiments.ticket_reporter_lab.ticket_reporter import prepare_ticket, ticket_arguments
from services.agent import registry

async def run_case(name, raw, corrected, catalog, output, review=None):
    requests, investigation_dispatches = [], []
    real_dispatch = registry.call_tool

    def record_dispatch(tool, args):
        investigation_dispatches.append({"tool": tool, "args": deepcopy(args)})
        return real_dispatch(tool, args)

    async def correct(request):
        requests.append({"input": deepcopy(request), "output": deepcopy(corrected)})
        return deepcopy(corrected)

    with MonkeyPatch.context() as patch:
        # 覆盖整个 Reporter 调用区间，单独核对有没有重新调用调查工具。
        patch.setattr(registry, "call_tool", record_dispatch)
        decision = (await prepare_ticket(raw, catalog, correct) if review is None else
                    await prepare_reviewed_ticket(raw, catalog, correct, review))
    assert investigation_dispatches == []
    assert len(requests) == decision.correction_attempts <= 1
    entry = {
        "name": name, "input": raw,
        "decision": {**asdict(decision), "ticket": decision.ticket.model_dump() if decision.ticket else None},
        "scripted_correction_calls": requests,
        "investigation_dispatches_during_reporter": investigation_dispatches,
        "body_review_enabled": review is not None,
        "approval_started": False, "approval_cases": {},
    }
    if decision.status == "ready_for_approval":
        arguments = ticket_arguments(decision, catalog)
        entry["approval_started"] = True
        entry["approval_arguments"] = arguments
        for approved in (True, False):
            choice = "approved" if approved else "rejected"
            result = await approval_case(arguments, approved, output / name / choice)
            assert all(row["name"] == "draft_ticket" for row in result["dispatches"])
            if approved:
                path = next((output / name / choice / "tickets").glob("*.md"))
                body = path.read_text(encoding="utf-8")
                assert all(row["observation"] in body for row in catalog if row["evidence_id"] in decision.ticket.evidence)
            entry["approval_cases"][choice] = result
    else:
        assert decision.ticket is None
        entry["user_message"] = "本次结果尚不能生成可审批工单。请根据所列缺口决定是否继续调查，或结束本次诊断。"
        entry["user_decision"] = "pending"
        assert not list((output / name).rglob("*.md"))
    return entry


async def run(output: Path) -> dict:
    lab = Path(__file__).parent / "ticket_reporter_lab"
    data = json.loads((lab / "samples.json").read_text())
    variant = json.loads((lab / "contradiction.json").read_text())
    missing, complete = [row["result"] for row in data["cases"]]
    matched = deepcopy(variant["input"])
    matched["root_cause"] = "POOL_MAX=20 导致连接排队超时。"
    output.mkdir(parents=True, exist_ok=False)
    cases = [
        ("missing_evidence", missing, data["evidence_catalog"], "supported"),
        ("complete_supported", complete, data["evidence_catalog"], "supported"),
        ("conflicting_original", variant["input"], variant["evidence_catalog"], "contradicted"),
        ("matching_number_without_support", matched, variant["evidence_catalog"], "insufficient"),
    ]
    results = []
    for name, raw, catalog, verdict in cases:
        reviews = []
        async def review(request):
            result = {"verdict": verdict, "reason": "脚本合成审查；验证处理分支，不测模型判别能力。",
                      "citations": [{"evidence_id": row["evidence_id"], "quote": row["observation"]} for row in catalog]}
            reviews.append({"request": deepcopy(request), "response": result})
            return result
        row = await run_case(name, raw, None, catalog, output, review)
        row["scripted_reviews"] = reviews
        results.append(row)
    checks = {
        "only_supported_complete_ticket_reaches_approval": [row["approval_started"] for row in results] == [False, True, False, False],
        "missing_evidence_stops_before_review": results[0]["scripted_reviews"] == [],
        "no_investigation_during_reporter": all(not row["investigation_dispatches_during_reporter"] for row in results),
        "approval_only_writes_after_acceptance": all(
            case["snapshots"][1]["tool_executions"] == 0 and case["snapshots"][-1]["tool_executions"] == int(case["approved"])
            for case in results[1]["approval_cases"].values()),
    }
    result = {"scope": "隔离Reporter；合成诊断与审查；真实agent_loop/registry/draft_ticket；通过既有resolve_approval注入进程内决议。",
              "real_model_requests": 0, "checks": checks, "passed": all(checks.values()), "cases": results}
    (output / "summary.json").write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n")
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-dir", type=Path, required=True)
    args = parser.parse_args()
    result = asyncio.run(run(args.output_dir))
    print(json.dumps({"passed": result["passed"], "checks": result["checks"], "real_model_requests": 0}, ensure_ascii=False, indent=2))
    raise SystemExit(0 if result["passed"] else 1)
