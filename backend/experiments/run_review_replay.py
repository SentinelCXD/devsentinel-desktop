"""固定已有评估请求，只增补可调查定义；不重新规划、执行工具或重跑整图。"""

import argparse
from copy import deepcopy
from datetime import datetime
import json
from pathlib import Path
from zoneinfo import ZoneInfo

from experiments.plan_execute import review_update
from experiments.plan_execute_model import AssessmentOutput
from experiments.run_token_compare import REVIEW_EXECUTABLE_RULE, STAGE_PROMPTS
from experiments.run_tool_compare import write_json


def prepare_replay(baseline: dict) -> tuple[dict, dict]:
    reviews = [row for row in baseline["strategy_calls"] if row["stage"] == "review"]
    if not reviews:
        raise ValueError("基线没有 review 调用")
    target = reviews[-1]
    candidates = [row["request"] for row in baseline["sdk_calls"] if row["stage"] == "review"
                  and json.loads(row["request"]["messages"][1]["content"])["steps_used"] == target["input"]["steps_used"]]
    if not candidates:
        raise ValueError("找不到与策略输入对应的 SDK 请求")
    original = candidates[-1]
    request = deepcopy(original)
    prompt = request["messages"][0]["content"]
    if prompt.count(STAGE_PROMPTS["review"]) != 1 or REVIEW_EXECUTABLE_RULE in prompt:
        raise ValueError("基线提示不符，拒绝静默替换不同实验")
    request["messages"][0]["content"] = prompt.replace(
        STAGE_PROMPTS["review"], STAGE_PROMPTS["review"] + REVIEW_EXECUTABLE_RULE, 1)
    return request, {"original_request": original, "baseline_review": target}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--baseline", required=True, type=Path, help="已有 token_compare 目录")
    parser.add_argument("--live", action="store_true")
    parser.add_argument("--output-dir", type=Path)
    args = parser.parse_args()
    baseline = json.loads((args.baseline / "graph.json").read_text(encoding="utf-8"))
    request, source = prepare_replay(baseline)
    output = args.output_dir or Path(__file__).resolve().parents[1] / "eval/runs" / (
        datetime.now(ZoneInfo("Asia/Shanghai")).strftime("%Y%m%d_%H%M%S_%f") + "_review_replay")
    output.mkdir(parents=True, exist_ok=False)
    write_json(output / "request.json", request)
    write_json(output / "source.json", {"baseline": str(args.baseline), **source})
    if not args.live:
        print(f"已保存隔离回放方案，未请求模型：{output}")
        return 0
    from openai import OpenAI
    from services.llm.client import provider

    # 凭据只用于现有服务；请求模型保持基线值，避免配置改变却误称固定模型。
    with OpenAI(api_key=provider.api_key, base_url=provider.base_url, max_retries=0, timeout=60) as client:
        response = client.chat.completions.create(**request)
    write_json(output / "response.json", response.model_dump(mode="json"))
    revised = AssessmentOutput.model_validate_json(response.choices[0].message.content).model_dump()
    state = source["baseline_review"]["input"]
    # review_update 仅需要这些业务状态；不执行图或工具。
    before = review_update(state, source["baseline_review"]["output"])
    after = review_update(state, revised)
    summary = {"baseline_output": source["baseline_review"]["output"], "replay_output": revised,
               "baseline_route": before, "replay_route": after,
               "usage": response.usage.model_dump() if response.usage else None,
               "finish_reason": response.choices[0].finish_reason,
               "scope": "固定一次评估输入，仅增加定义；一次采样，不能证明稳定修复或整图 token 节省。"}
    write_json(output / "summary.json", summary)
    text = ["# 固定输入的评估提示回放", "",
            "工具 schema、已见 E1/E2、剩余计划、用户问题、输出 schema、模型及请求参数固定；只增加 can_investigate 定义。", "",
            f"基线：can_investigate={summary['baseline_output']['can_investigate']}，next={before['next_node']}。",
            f"回放：can_investigate={revised['can_investigate']}，next={after['next_node']}。", "",
            "回放 reason：" + revised["reason"], "",
            "保留 sufficient=false 与缺口是关键；结束调查不等于确认根因。",
            "没有重新运行 planner、report 或工具，不能把旧轨迹中的 1284 token 直接记为实测节省。",
            "单次回放是支持提示定义假设的观察，不是稳定性或框架优劣结论。", ""]
    (output / "report.md").write_text("\n".join(text), encoding="utf-8")
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    print(f"产物：{output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
