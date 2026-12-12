"""按 AgentScope 2.0.13 官方入口验证消息与事件，模型边界使用离线固定响应。"""

import argparse
import asyncio
from datetime import datetime
from importlib.metadata import distributions, version
import json
from pathlib import Path
import platform
from unittest.mock import patch
from zoneinfo import ZoneInfo

from agentscope.agent import Agent
from agentscope.credential import OpenAICredential
from agentscope.message import Msg, TextBlock, UserMsg
from agentscope.model import ChatResponse, OpenAIChatModel
from agentscope.tool import Toolkit

QUESTION = "Hello, who are you?"
ANSWER = "AgentScope 离线消息链路已连通。"


async def run(output: Path) -> int:
    """保留真实 Agent 循环，只替换不会访问 provider 的模型边界。"""
    inputs = []
    model = OpenAIChatModel(
        credential=OpenAICredential(api_key="unused-offline-placeholder"),
        model="fixture-script-v1",
        stream=False,
        max_retries=0,
    )

    async def fixed_response(model_name, messages, **kwargs):
        inputs.append({
            "model": model_name,
            "messages": [m.model_dump(mode="json") for m in messages],
            "formatted_messages": await model.formatter.format(messages),
            "tools": kwargs.get("tools"),
        })
        return ChatResponse(content=[TextBlock(text=ANSWER)], is_last=True)

    agent = Agent(
        name="Friday",
        system_prompt="You are a helpful assistant named Friday.",
        model=model,
        toolkit=Toolkit(),
    )
    events, final = [], None
    with patch.object(model, "_call_api", side_effect=fixed_response):
        async for item in agent.reply_stream(
            UserMsg(name="user", content=QUESTION), yield_final_msg=True,
        ):
            if isinstance(item, Msg):
                final = item.model_dump(mode="json")
            else:
                events.append(item.model_dump(mode="json"))

    checks = {
        "one_model_request": len(inputs) == 1,
        "user_question_visible": len(inputs) == 1 and any(
            m["role"] == "user" and any(
                b.get("text") == QUESTION for b in m["content"]
            ) for m in inputs[0]["messages"]
        ),
        "final_answer_matches": final is not None and [
            b["text"] for b in final["content"] if b["type"] == "text"
        ] == [ANSWER],
        "completed": final is not None and final["finished_reason"] == "completed",
        "no_tool_events": not any("tool" in e["type"] for e in events),
    }
    result = {
        "mode": "offline_quickstart_model_boundary_replaced",
        "python": platform.python_version(),
        "versions": {p: version(p) for p in ("agentscope", "openai", "mcp", "jsonschema")},
        "source": "https://docs.agentscope.io/en/versions/2.0.13/quickstart",
        "inputs": inputs, "events": events, "final_message": final, "checks": checks,
    }
    output.mkdir(parents=True, exist_ok=False)
    (output / "quickstart.json").write_text(
        json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8",
    )
    locked = sorted(
        f"{d.metadata['Name']}=={d.version}" for d in distributions() if d.metadata["Name"]
    )
    (output / "requirements.freeze.txt").write_text("\n".join(locked) + "\n", encoding="utf-8")
    print(json.dumps({"checks": checks, "versions": result["versions"], "output": str(output)},
                     ensure_ascii=False, indent=2))
    return 0 if all(checks.values()) else 1


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-dir", type=Path)
    args = parser.parse_args()
    output = args.output_dir or Path(__file__).resolve().parents[2] / "eval/runs" / (
        datetime.now(ZoneInfo("Asia/Shanghai")).strftime("%Y%m%d_%H%M%S_%f")
        + "_agentscope_quickstart"
    )
    return asyncio.run(run(output))


if __name__ == "__main__":
    raise SystemExit(main())
