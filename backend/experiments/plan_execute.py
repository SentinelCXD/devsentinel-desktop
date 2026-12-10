"""独立图实验复用现有工具，让调查策略与图的状态更新分别验证。"""

import asyncio
import json
import operator
from collections.abc import Awaitable, Callable
from copy import deepcopy
from typing import Annotated, Any, Literal, TypedDict
from uuid import uuid4

from langgraph.graph import END, START, StateGraph
from langgraph.types import StreamWriter


class PlanItem(TypedDict):
    goal: str
    tool: Literal["read_log", "search_code", "git_log", "git_show", "search_docs"]
    args: dict[str, Any]


class Assessment(TypedDict):
    sufficient: bool
    need_replan: bool
    can_investigate: bool
    gaps: list[str]


class InvestigationState(TypedDict):
    question: str
    plan: list[PlanItem]
    evidence: Annotated[list[dict], operator.add]
    events: Annotated[list[dict], operator.add]
    gaps: list[str]
    steps_used: int
    max_steps: int
    next_node: str
    stop_reason: str
    conclusion_status: str
    answer: str
    review_reason: str
    tool_failures: dict[str, int]


Planner = Callable[[InvestigationState], Awaitable[list[PlanItem]]]
Assessor = Callable[[InvestigationState], Awaitable[Assessment]]
Reporter = Callable[[InvestigationState], Awaitable[str]]
Dispatch = Callable[[str, dict], str]
READ_TOOLS = frozenset({"read_log", "search_code", "git_log", "git_show", "search_docs"})
MAX_TOOL_FAILURES = 2


def initial_state(question: str, max_steps: int = 6) -> InvestigationState:
    if max_steps < 0:
        raise ValueError("max_steps 不能为负数")
    return {
        "question": question, "plan": [], "evidence": [], "events": [],
        "gaps": [], "steps_used": 0, "max_steps": max_steps,
        "next_node": "", "stop_reason": "", "conclusion_status": "insufficient",
        "answer": "",
        "review_reason": "",
        "tool_failures": {},
    }


def executable_plan(state: InvestigationState) -> list[PlanItem]:
    """旧计划也可能包含刚被停用的工具，不能只过滤模型新生成的计划。"""
    failures = state["tool_failures"]
    remaining_plan = []
    for item in state["plan"]:
        if failures.get(item["tool"], 0) < MAX_TOOL_FAILURES:
            remaining_plan.append(item)
    return remaining_plan


def review_update(state: InvestigationState, assessment: Assessment) -> dict:
    """停止原因与证据充分性分开保存，避免把预算耗尽解释成已确认。"""
    remaining_plan = executable_plan(state)
    update = {"plan": remaining_plan, "gaps": assessment["gaps"], "next_node": "report",
              "stop_reason": "", "conclusion_status": "insufficient",
              "review_reason": assessment.get("reason", "")}
    if assessment["sufficient"]:
        update.update(stop_reason="evidence_sufficient", conclusion_status="supported")
    elif state["steps_used"] >= state["max_steps"]:
        update["stop_reason"] = "step_limit"
    elif not assessment["can_investigate"]:
        update["stop_reason"] = "no_available_investigation"
    elif assessment["need_replan"] or not remaining_plan:
        update["next_node"] = "planner"
    else:
        update["next_node"] = "executor"
    return update


def existing_dispatch(name: str, arguments: dict) -> str:
    """只接入本次实验的既有只读工具，不改变注册表或审批实现。"""
    if name not in READ_TOOLS:
        return f"[错误] 本实验不提供工具: {name}"
    from services.agent.registry import call_tool

    return call_tool(name, arguments)


async def execute_one(state: InvestigationState, dispatch: Dispatch,
                      writer: StreamWriter | None = None) -> dict:
    """只返回新增记录，使追加 reducer 不会重复保存历史。"""
    remaining_plan = executable_plan(state)
    if state["steps_used"] >= state["max_steps"] or not remaining_plan:
        raise ValueError("executor 前置条件未满足：预算耗尽或计划为空")
    item = deepcopy(remaining_plan[0])
    call_id = uuid4().hex
    call_event = {"type": "tool_call", "id": call_id, "name": item["tool"],
                  "args": json.dumps(item["args"], ensure_ascii=False)}
    if writer is not None:
        writer(call_event)
    # 与生产循环一样，同步 I/O 交给线程；custom 让调用先于结果对消费者可见。
    if item["tool"] not in READ_TOOLS:
        result = f"[错误] 本实验不提供工具: {item['tool']}"
    else:
        try:
            result = await asyncio.to_thread(dispatch, item["tool"], item["args"])
        except Exception as exc:
            result = f"[错误] 工具执行异常: {type(exc).__name__}: {exc}"
    failures = state["tool_failures"].copy()
    name = item["tool"]
    if result.startswith("[错误]"):
        failures[name] = failures.get(name, 0) + 1
    else:
        failures[name] = 0
    result_event = {"type": "tool_result", "id": call_id,
                    "name": item["tool"], "result": result[:2000]}
    if writer is not None:
        writer(result_event)
    return {
        "plan": remaining_plan[1:], "steps_used": state["steps_used"] + 1,
        "evidence": [{"evidence_id": f"E{state['steps_used'] + 1}",
                      "tool_call_id": call_id, "tool": item["tool"],
                      "args": item["args"], "observation": result}],
        "events": [call_event, result_event],
        "tool_failures": failures,
    }


def build_graph(planner: Planner, assessor: Assessor, reporter: Reporter,
                dispatch: Dispatch = existing_dispatch):
    """策略通过回调接入，测试与真实运行共享同一张图及执行节点。"""
    async def plan(state):
        remaining = await planner(deepcopy(state))
        return {"plan": remaining}

    async def execute(state, writer: StreamWriter):
        step = {"type": "step", "name": f"investigate_{state['steps_used'] + 1}",
                "label": f"第 {state['steps_used'] + 1} 次工具调查"}
        writer(step)
        update = await execute_one(state, dispatch, writer)
        return {**update, "events": [step, *update["events"]]}

    async def review(state):
        assessment = await assessor(deepcopy(state))
        return review_update(state, assessment)

    async def report(state, writer: StreamWriter):
        step = {"type": "step", "name": "report", "label": "综合已有证据"}
        writer(step)
        answer = await reporter(deepcopy(state))
        event = {"type": "content", "text": answer}
        writer(event)
        return {"answer": answer, "events": [step, event]}

    def entry_guard(state):
        if state["steps_used"] >= state["max_steps"]:
            return {"next_node": "report", "stop_reason": "step_limit"}
        return {"next_node": "planner"}

    def plan_guard(state):
        if state["steps_used"] >= state["max_steps"]:
            return {"next_node": "report", "stop_reason": "step_limit"}
        remaining_plan = executable_plan(state)
        if not remaining_plan:
            return {"plan": [], "next_node": "report", "stop_reason": "no_executable_plan"}
        return {"plan": remaining_plan, "next_node": "executor"}

    graph = StateGraph(InvestigationState)
    for name, node in [("entry_guard", entry_guard), ("planner", plan),
                       ("plan_guard", plan_guard), ("executor", execute),
                       ("review", review), ("report", report)]:
        graph.add_node(name, node)
    graph.add_edge(START, "entry_guard")
    graph.add_conditional_edges("entry_guard", lambda s: s["next_node"],
                                {"planner": "planner", "report": "report"})
    graph.add_edge("planner", "plan_guard")
    graph.add_conditional_edges("plan_guard", lambda s: s["next_node"],
                                {"executor": "executor", "report": "report"})
    graph.add_edge("executor", "review")
    graph.add_conditional_edges("review", lambda s: s["next_node"],
                                {name: name for name in ("executor", "planner", "report")})
    graph.add_edge("report", END)
    return graph.compile()
