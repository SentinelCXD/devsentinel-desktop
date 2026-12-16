"""实验内 Reporter：结构、证据引用和后续人工决定分开表达。"""

from collections.abc import Awaitable, Callable
from copy import deepcopy
from dataclasses import dataclass
from typing import Literal

from pydantic import ValidationError

from .ticket_contract import TicketDraft


Corrector = Callable[[dict], Awaitable[dict]]


@dataclass(frozen=True)
class ReporterDecision:
    status: Literal["ready_for_approval", "needs_user_decision"]
    ticket: TicketDraft | None
    issues: list[str]
    correction_attempts: int = 0


def check_candidate(raw: dict, valid_ids: set[str]) -> tuple[TicketDraft | None, list[str]]:
    try:
        ticket = TicketDraft.model_validate(raw)
    except ValidationError as exc:
        return None, [
            f"{'.'.join(map(str, error['loc']))}: {error['msg']}"
            for error in exc.errors(include_input=False, include_url=False)
        ]
    unknown = sorted(set(ticket.evidence) - valid_ids)
    return ticket, [f"evidence 引用了本次证据表中不存在的 ID: {', '.join(unknown)}"] if unknown else []


async def prepare_ticket(raw: dict, evidence_catalog: list[dict], correct: Corrector) -> ReporterDecision:
    """仅给引用错误一次修正机会；没有向调查工具分发调用的入口。"""
    original, catalog = deepcopy(raw), deepcopy(evidence_catalog)
    valid_ids = {row["evidence_id"] for row in catalog}
    ticket, issues = check_candidate(original, valid_ids)
    if not issues:
        return ReporterDecision("ready_for_approval", ticket, [])
    if ticket is None:
        return ReporterDecision("needs_user_decision", None, issues)

    request = {
        "original_result": deepcopy(original),
        "evidence_catalog": deepcopy(catalog),
        "issues": issues.copy(),
        "instruction": (
            "只根据已有可见证据修正表述和引用，不调用调查工具、不增加证据；"
            "不能把编号替换当成内容支持，不得将尚未证实的根因改写为已确认。"
            "返回符合原工单结构的对象；无法修正时保留缺口。"
        ),
    }
    try:
        corrected = await correct(request)
    except Exception as exc:
        return ReporterDecision("needs_user_decision", None, [
            *issues, f"Reporter 自纠未完成: {type(exc).__name__}",
        ], correction_attempts=1)

    ticket, remaining_issues = check_candidate(corrected, valid_ids)
    if remaining_issues:
        return ReporterDecision("needs_user_decision", None, remaining_issues, correction_attempts=1)
    return ReporterDecision("ready_for_approval", ticket, [], correction_attempts=1)


def ticket_arguments(decision: ReporterDecision, evidence_catalog: list[dict]) -> dict:
    if decision.status != "ready_for_approval" or decision.ticket is None:
        raise ValueError("当前结果不能进入工单审批")
    catalog = {row["evidence_id"]: row for row in evidence_catalog}
    ticket, issues = check_candidate(decision.ticket.model_dump(), set(catalog))
    if issues:
        raise ValueError("当前证据检查未通过，不能进入工单审批")
    evidence_text = "\n".join(
        f"- [{evidence_id}] {catalog[evidence_id]['source']}\n  {catalog[evidence_id]['observation']}"
        for evidence_id in dict.fromkeys(ticket.evidence)
    )
    return {
        "title": ticket.title, "severity": "high",
        "root_cause": f"{ticket.root_cause}\n\n证据引用（本地合成资料）：\n{evidence_text}",
        "suggested_fix": ticket.suggested_fix,
    }
