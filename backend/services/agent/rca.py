"""把调查资料组织成可核对的 RCA 报告。

报告只从本机已保存的调查记录生成。模型的自然语言回复保留为待核对摘要，
只有用户明确归档的案例才会把根因标为已确认，避免把模型措辞当成事实。
"""

from __future__ import annotations

from datetime import datetime, timezone
import json
import re
import sqlite3
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from .attribution import build_attribution
from .evidence_store import EvidenceStore
from .memory_store import MemoryStore
from .run_store import RunStore
from .source_store import sources_for_investigation
from .storage import connect
from .tools import _truncate


RCA_STATUS = Literal["unconfirmed", "confirmed", "retracted"]
ASSERTION_KIND = Literal["fact", "hypothesis"]
ASSERTION_STATUS = Literal["observed", "candidate", "confirmed", "contradicted"]
_EVIDENCE_ID = re.compile(r"\bE-[A-Za-z0-9_-]+")


class RCAAssertion(BaseModel):
    """一条可回查的事实或假设。"""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    kind: ASSERTION_KIND
    status: ASSERTION_STATUS
    text: str = Field(min_length=1, max_length=2400)
    evidence_ids: list[str] = Field(default_factory=list, max_length=20)


class RCAEvidenceReference(BaseModel):
    """报告中的证据索引，不重复保存完整工具正文。"""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    evidence_id: str = Field(min_length=1, max_length=80)
    run_id: str = Field(min_length=1, max_length=80)
    tool: str = Field(min_length=1, max_length=120)
    source: str = Field(min_length=1, max_length=1200)
    excerpt: str = Field(min_length=1, max_length=800)


class RCAReport(BaseModel):
    """一次调查当前可交付的 RCA 资料包。

    ``unconfirmed`` 是默认状态；模型回复中的“根因”只进入 hypotheses，
    不能自动升级为 confirmed。confirmed/retracted 只来自历史案例的人工操作。
    """

    model_config = ConfigDict(extra="forbid")

    schema_version: Literal["1"] = "1"
    investigation_id: str
    run_id: str | None = None
    status: RCA_STATUS
    summary: str = Field(min_length=1, max_length=4000)
    latest_answer: str = Field(default="", max_length=12000)
    assertions: list[RCAAssertion] = Field(default_factory=list, max_length=60)
    evidence: list[RCAEvidenceReference] = Field(default_factory=list, max_length=50)
    citation_status: Literal["none", "valid", "invalid"] = "none"
    invalid_evidence_ids: list[str] = Field(default_factory=list, max_length=20)
    gaps: list[str] = Field(default_factory=list, max_length=20)
    next_steps: list[str] = Field(default_factory=list, max_length=20)
    generated_at: str


def extract_evidence_ids(text: str) -> list[str]:
    """按出现顺序提取回复中明确写出的证据 ID。"""

    return list(dict.fromkeys(_EVIDENCE_ID.findall(text or "")))


def validate_evidence_ids(evidence_ids: list[str], available_ids: set[str]) -> None:
    """校验报告引用是否属于当前调查，供 API 和测试共同使用。"""

    unknown = sorted(set(evidence_ids) - available_ids)
    if unknown:
        raise ValueError(f"报告引用了当前调查不存在的证据 ID：{', '.join(unknown)}")


def _latest_answer(investigation_id: str, run_id: str | None) -> str:
    """所选轮次没有回复时保持空白，避免把后续调查的归因写进旧报告。"""

    try:
        with connect() as db:
            rows = db.execute(
                "SELECT messages FROM investigation_turns WHERE investigation_id=? "
                "AND (? IS NULL OR turn_id=?) ORDER BY sequence DESC",
                (investigation_id, run_id, run_id),
            ).fetchall()
    except sqlite3.OperationalError:
        return ""

    for row in rows:
        try:
            messages = json.loads(row["messages"])
        except (TypeError, json.JSONDecodeError):
            continue
        for message in reversed(messages):
            if (message.get("role") == "assistant" and not message.get("tool_calls")
                    and isinstance(message.get("content"), str) and message["content"].strip()):
                return message["content"]
    return ""


def _evidence_refs(rows: list[dict]) -> list[RCAEvidenceReference]:
    return [
        RCAEvidenceReference(
            evidence_id=row["evidence_id"],
            run_id=row["run_id"],
            tool=row["tool"],
            source=row["source"][:1200],
            excerpt=_truncate(row["observation"].splitlines(), 8)[:800] or "(空结果)",
        )
        for row in rows
    ]


def _report_sources(investigation_id: str, run_id: str | None, *, latest: bool) -> list[str]:
    """旧轮次只看结束前已登记的来源，避免后续上传影响旧报告的现场和取证缺口。"""
    sources = sources_for_investigation(investigation_id)
    if not sources or not run_id:
        return []
    state = RunStore().state(run_id, investigation_id)
    # 两处时间均由本机服务以 UTC ISO 记录。没有生命周期记录的旧轮次只能依赖已存证据。
    cutoff = state.get("finished_at") if state else None
    if not cutoff and not latest:
        return []
    return [row["source_id"] for row in sources if not cutoff or row["created_at"] <= cutoff]


def build_rca_report(investigation_id: str, run_id: str | None = None) -> RCAReport:
    """从已保存的证据、回复和人工案例构建报告。

    这是一个确定性投影：刷新页面、重启服务或重复读取都不会重新调用模型，
    也不会把后续调查的证据写回较早的运行。
    """

    store = EvidenceStore()
    runs = store.runs(investigation_id)
    selected_run = next((row for row in runs if row["run_id"] == run_id), None) if run_id else None
    selected_run = selected_run or (runs[-1] if runs else None)
    selected_run_id = selected_run["run_id"] if selected_run else None
    answer = _latest_answer(investigation_id, selected_run_id)

    visible_run_ids = {row["run_id"] for row in runs}
    if selected_run_id is not None:
        selected_index = next(
            (index for index, row in enumerate(runs) if row["run_id"] == selected_run_id),
            len(runs) - 1,
        )
        visible_run_ids = {row["run_id"] for row in runs[:selected_index + 1]}
    rows = [row for row in store.evidence(investigation_id) if row["run_id"] in visible_run_ids]
    cited_ids = extract_evidence_ids(answer)
    all_ids = {row["evidence_id"] for row in rows}
    invalid_ids = sorted(set(cited_ids) - all_ids)
    valid_cited_ids = [evidence_id for evidence_id in cited_ids if evidence_id in all_ids]
    current = MemoryStore().current(investigation_id)
    case_run_id = current.get("confirmation_run_id") if current else None
    case_is_visible = current is not None and (
        case_run_id is None or case_run_id in visible_run_ids
    )
    # 优先保留已引用的原文，再用最近的工具结果补满 v1 的 50 条索引。
    overflow = len(rows) > 50
    if overflow:
        pinned = set(valid_cited_ids[:20])
        if case_is_visible:
            pinned.update(item["evidence_id"] for item in current.get("evidence", []) if item["evidence_id"] in all_ids)
        remaining = [row["evidence_id"] for row in rows if row["evidence_id"] not in pinned]
        pinned.update(remaining[-(50 - len(pinned)):])
        rows = [row for row in rows if row["evidence_id"] in pinned]
    refs = _evidence_refs(rows)
    available_ids = {row.evidence_id for row in refs}
    if case_is_visible and current["status"] == "active":
        status: RCA_STATUS = "confirmed"
        summary = current["root_cause"]
        case_evidence = [
            item["evidence_id"] for item in current.get("evidence", [])
            if item.get("evidence_id") in available_ids
        ]
        assertions = [RCAAssertion(
            kind="hypothesis",
            status="confirmed",
            text=current["root_cause"],
            evidence_ids=case_evidence,
        )]
        gaps = []
        next_steps = ["按适用条件复测并记录结果；如现场条件变化，重新核对本案例是否仍适用。"]
    elif case_is_visible and current["status"] == "retracted":
        status = "retracted"
        summary = (answer or current["root_cause"])[:4000]
        assertions = [RCAAssertion(
            kind="hypothesis",
            status="contradicted",
            text=current["root_cause"],
            evidence_ids=[
                item["evidence_id"] for item in current.get("evidence", [])
                if item.get("evidence_id") in available_ids
            ],
        )]
        gaps = ["历史案例已撤回，当前调查没有已确认根因。"]
        next_steps = ["重新核对现场证据并在确认前完成必要复测。"]
    else:
        status = "unconfirmed"
        summary = _truncate(answer.splitlines(), 30)[:4000] if answer else "尚未生成诊断结论。"
        assertions = []
        if answer:
            assertions.append(RCAAssertion(
                kind="hypothesis",
                status="candidate",
                text=_truncate(answer.splitlines(), 30)[:2400],
                evidence_ids=valid_cited_ids[:20],
            ))
        gaps = ["根因尚未经过用户明确确认和归档。"]
        if not rows:
            gaps.append("本次尚未保存现场工具证据。")
        elif not valid_cited_ids:
            gaps.append("当前回复没有可回查的 E-* 证据引用。")
        next_steps = ["打开证据原文，核对候选解释与时间、配置或发布事实。"]
        if rows:
            next_steps.append("补齐能区分剩余候选原因的运行证据，再决定是否确认根因。")

    if rows:
        assertions = [
            RCAAssertion(
                kind="fact",
                status="observed",
                text=(
                    f"{row['tool']} 返回的现场原文摘要：\n"
                    f"{_truncate(row['observation'].splitlines(), 8)[:2200]}"
                ),
                evidence_ids=[row["evidence_id"]],
            )
            for row in rows[-20:]
        ] + assertions

    scope = store.run_context(selected_run_id) if selected_run_id else None
    sources = _report_sources(investigation_id, selected_run_id, latest=bool(runs and selected_run == runs[-1]))
    attribution = build_attribution(rows, scope, source_ids=sources)
    assertions = [
        RCAAssertion(kind="fact", status="observed", text=text, evidence_ids=ids)
        for text, ids in attribution.facts
    ] + assertions
    if overflow:
        gaps.append("证据超过报告上限，仅索引优先引用和近期的 50 条，归因基于该范围。")
    if len(cited_ids) > 20:
        gaps.append("回复引用超过 20 条，候选和无效引用索引分别最多展示 20 条。")
    gaps.extend(attribution.gaps)
    next_steps.extend(attribution.next_steps)

    citation_status: Literal["none", "valid", "invalid"]
    if not cited_ids:
        citation_status = "valid" if any(
            assertion.evidence_ids for assertion in assertions
        ) else "none"
    elif invalid_ids:
        citation_status = "invalid"
        gaps.insert(0, "回复中存在无法回查的证据引用：" + "、".join(invalid_ids[:20]))
    else:
        citation_status = "valid"

    # 让结构化报告在构建时再次检查引用闭包；若未来增加报告来源，
    # 这个校验会阻止新字段绕过当前调查边界。
    validate_evidence_ids(
        [evidence_id for assertion in assertions for evidence_id in assertion.evidence_ids],
        available_ids,
    )
    gaps = list(dict.fromkeys(gaps))
    if len(gaps) > 20:
        gaps = gaps[:19] + ["缺口超过展示上限。样本不代表全量影响，请回查时间窗、版本和原始记录。"]
    return RCAReport(
        investigation_id=investigation_id,
        run_id=selected_run_id,
        status=status,
        summary=summary,
        latest_answer=answer[:12000],
        assertions=assertions,
        evidence=refs,
        citation_status=citation_status,
        invalid_evidence_ids=invalid_ids[:20],
        gaps=gaps,
        next_steps=list(dict.fromkeys(next_steps))[:20],
        generated_at=datetime.now(timezone.utc).isoformat(),
    )
