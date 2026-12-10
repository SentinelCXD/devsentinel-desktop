"""隔离提示变量，确保评估回放不悄悄更改证据、schema 或模型参数。"""

from copy import deepcopy
import json

import pytest

pytest.importorskip("langgraph")
pytest.importorskip("jsonschema")

from experiments.plan_execute import initial_state, review_update
from experiments.run_review_replay import prepare_replay
from experiments.run_token_compare import COMMON_PROMPT, REVIEW_EXECUTABLE_RULE, STAGE_PROMPTS


def baseline():
    state = initial_state("调查合成超时")
    state.update(steps_used=2, plan=[], gaps=["并发量与部署映射"])
    assessment = {"sufficient": False, "need_replan": False, "can_investigate": True,
                  "gaps": ["并发量与部署映射"], "reason": "现有工具无法取得这些资料"}
    request = {"model": "fixed-model", "temperature": 0, "max_tokens": 800,
               "response_format": {"type": "json_object"}, "messages": [
                   {"role": "system", "content": COMMON_PROMPT + STAGE_PROMPTS["review"] + "\nJSON Schema: ..."},
                   {"role": "user", "content": json.dumps(state, ensure_ascii=False)}]}
    return {"strategy_calls": [{"stage": "review", "input": state, "output": assessment}],
            "sdk_calls": [{"stage": "review", "request": request}]}


def test_replay_changes_only_one_prompt_definition_without_mutating_baseline():
    original = baseline()
    before = deepcopy(original)
    request, source = prepare_replay(original)
    assert original == before
    expected = deepcopy(source["original_request"])
    expected["messages"][0]["content"] = expected["messages"][0]["content"].replace(
        STAGE_PROMPTS["review"], STAGE_PROMPTS["review"] + REVIEW_EXECUTABLE_RULE)
    assert request == expected
    assert request["messages"][1:] == source["original_request"]["messages"][1:]


def test_false_can_investigate_reports_without_asserting_sufficient_evidence():
    target = baseline()["strategy_calls"][0]
    original = review_update(target["input"], target["output"])
    revised = review_update(target["input"], {**target["output"], "can_investigate": False})
    assert original["next_node"] == "planner"
    assert revised["next_node"] == "report"
    assert revised["stop_reason"] == "no_available_investigation"
    assert revised["conclusion_status"] == "insufficient"
    assert revised["gaps"] == target["output"]["gaps"]


def test_replay_rejects_already_modified_prompt():
    original = baseline()
    original["sdk_calls"][0]["request"]["messages"][0]["content"] += REVIEW_EXECUTABLE_RULE
    with pytest.raises(ValueError):
        prepare_replay(original)
