"""本机用户明确操作的历史案例入口，与模型工具和工单审批分开。"""

from typing import Literal
from uuid import UUID

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from .evidence_store import EvidenceStore
from .memory_store import MemoryStore, RevisionConflict
from .orchestrator import DEFAULT_TOKEN_BUDGET, RuntimeStopped, runtime_for, saved_evidence_report
from .reporter import review_case
from .rca import RCAReport, build_rca_report
from .source_store import sources_for_investigation
from .run_store import RunStore


router = APIRouter(prefix="/api/agent")
_confirming: set[UUID] = set()


class Confirmation(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    run_id: UUID
    service: str = Field(min_length=1, max_length=100)
    symptom: str = Field(min_length=1, max_length=1000)
    root_cause: str = Field(min_length=1, max_length=2000)
    applicability: str = Field(min_length=1, max_length=1000)
    evidence_ids: list[str] = Field(min_length=1, max_length=8)
    confirmed_by: str = Field(min_length=1, max_length=100)
    reason: str = Field(min_length=1, max_length=1000)
    expected_revision: int = Field(default=0, ge=0)
    confirm: Literal[True]


class Withdrawal(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    expected_revision: int = Field(ge=1)
    confirmed_by: str = Field(min_length=1, max_length=100)
    reason: str = Field(min_length=1, max_length=1000)
    confirm: Literal[True]


@router.get("/investigations/{investigation_id}/knowledge")
async def knowledge(investigation_id: UUID):
    ident = str(investigation_id)
    store, memory = EvidenceStore(), MemoryStore()
    current = memory.current(ident)
    runs = store.runs(ident)
    usage = [{"run_id": row["run_id"], **store.usage(row["run_id"])} for row in runs]
    reports = {row["run_id"]: saved_evidence_report(store, ident, row["run_id"]) for row in usage
               if row["usage_complete"] and row["known_total_tokens"] >= DEFAULT_TOKEN_BUDGET}
    context = store.context(ident)
    runs_state = RunStore().list(ident)
    return {"evidence": store.evidence(ident), "case": current,
            "incident_context": context.as_data() if context is not None else None,
            "sources": sources_for_investigation(ident),
            "revisions": memory.revisions(current["case_id"]) if current else [],
            "usage": usage,
            "budget_report": reports.get(runs[-1]["run_id"]) if runs else None,
            "budget_reports": reports,
            "runs": runs_state,
            "rca_report": build_rca_report(ident, runs[-1]["run_id"] if runs else None).model_dump(mode="json")}


@router.get("/investigations/{investigation_id}/rca", response_model=RCAReport)
async def rca_report(investigation_id: UUID, run_id: UUID | None = None):
    """读取确定性 RCA 报告；刷新不会触发模型调用。"""

    return build_rca_report(str(investigation_id), str(run_id) if run_id else None).model_dump(mode="json")


@router.get("/memory")
async def memories():
    return {"cases": MemoryStore().cases()}


@router.post("/investigations/{investigation_id}/memory")
async def confirm_case(investigation_id: UUID, request: Confirmation):
    from .investigation import _running

    if investigation_id in _running or investigation_id in _confirming:
        raise HTTPException(409, detail="调查或案例复核仍在运行，请结束后再操作")
    _confirming.add(investigation_id)
    try:
        return await _confirm_case(investigation_id, request)
    finally:
        _confirming.discard(investigation_id)


async def _confirm_case(investigation_id: UUID, request: Confirmation):
    ident, run_id = str(investigation_id), str(request.run_id)
    store, memory = EvidenceStore(), MemoryStore()
    run = store.run(ident, run_id)
    if run is None:
        raise HTTPException(404, detail="找不到该调查运行，请先完成一次协作调查")
    evidence = [store.get(ident, key) for key in dict.fromkeys(request.evidence_ids)]
    if any(row is None or row["observation"].lstrip().startswith(("[错误]", "[未命中]", "[无日志]")) for row in evidence):
        raise HTTPException(422, detail="必须选择本次调查实际取得的有效证据")
    payload = request.model_dump(exclude={"run_id", "evidence_ids", "expected_revision", "confirm"})
    payload["confirmation_run_id"] = run_id
    payload["evidence"] = sorted(evidence, key=lambda row: row["evidence_id"])
    current = memory.current(ident)
    if current and current["status"] == "active" and all(current.get(key) == value for key, value in payload.items()):
        return {"case": current, "reused": True}
    if request.expected_revision != (current["revision"] if current else 0):
        raise HTTPException(409, detail="案例版本已变化，请刷新后重新检查")
    runtime = runtime_for(ident, run_id, run["question"])
    try:
        review = await review_case(runtime, request.root_cause, payload["evidence"])
        if review["verdict"] != "supported":
            raise HTTPException(409, detail={"message": "当前证据尚不能支持归档，请补查或修正根因", "review": review})
        payload["review"] = review
        saved = memory.save(ident, payload, request.expected_revision)
    except RevisionConflict as exc:
        raise HTTPException(409, detail=str(exc)) from exc
    except RuntimeStopped as exc:
        raise HTTPException(409, detail=str(exc)) from exc
    except (ValueError, TypeError) as exc:
        raise HTTPException(422, detail=f"复核未完成：{exc}") from exc
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(502, detail=f"复核模型请求失败：{type(exc).__name__}，未归档案例") from exc
    return {"case": saved, "usage": store.usage(run_id)}


@router.post("/memory/{case_id}/retract")
async def retract_case(case_id: str, request: Withdrawal):
    try:
        saved = MemoryStore().retract(case_id, request.expected_revision, request.confirmed_by, request.reason)
    except RevisionConflict as exc:
        raise HTTPException(409, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(422, detail=str(exc)) from exc
    return {"case": saved}
