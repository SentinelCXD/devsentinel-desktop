"""保持共享 fixture 的原始参数契约，将实际循环与结果回填交给 AgentScope。"""

from copy import deepcopy
import json

from agentscope.agent import Agent
from agentscope.message import ToolCallBlock, ToolResultState
from agentscope.permission import PermissionBehavior, PermissionDecision
from agentscope.tool import FunctionTool, Toolkit

from experiments.fixture_tools import FixtureTools, _truncate


def make_toolkit(tools: FixtureTools, wrapper_entries: list[dict]) -> Toolkit:
    """显式沿用 JSON schema，避免从 Python 签名推导出另一份契约。"""
    def wrap(name: str):
        def invoke(**arguments) -> str:
            wrapper_entries.append({"name": name, "args": deepcopy(arguments)})
            return tools(name, arguments)
        return invoke

    return Toolkit(tools=[
        FunctionTool(
            wrap(name), name=name, description=spec["description"],
            input_schema=deepcopy(spec["input_schema"]),
            is_read_only=True,
            permission=PermissionDecision(
                behavior=PermissionBehavior.ALLOW,
                message="Only this experiment's fixed synthetic read-only data.",
            ),
        ) for name, spec in tools.tools.items()
    ])


class RawFixtureAgent(Agent):
    """在框架修复参数之前检查原始 JSON；只用于锁定 2.0.13 的独立实验。

    两个下划线方法是私有扩展点，升级必须重跑分发与回填测试。
    拒绝时仍使用框架的错误结果写入和事件生成，不手工伪造上下文。
    """

    def __init__(self, *args, fixture_tools: FixtureTools, **kwargs):
        super().__init__(*args, **kwargs)
        self.fixture_tools = fixture_tools
        self.raw_checks: list[dict] = []

    async def _execute_tool_call(self, tool_call: ToolCallBlock, kept_rules=None):
        try:
            arguments = json.loads(tool_call.input)
        except (TypeError, ValueError):
            arguments = None
        validator = self.fixture_tools.validators.get(tool_call.name)
        valid = validator is not None and validator.is_valid(arguments)
        row = {
            "id": tool_call.id, "name": tool_call.name, "raw_input": tool_call.input,
            "args": deepcopy(arguments), "valid": valid,
            "body_calls_before": len(self.fixture_tools.body_calls),
        }
        self.raw_checks.append(row)
        if not valid:
            if arguments is None:
                result = _truncate(["[错误] 工具参数必须为合法 JSON 对象；本次未执行工具函数。"], 50)
            else:
                result = self.fixture_tools(tool_call.name, arguments)
            row["rejected_by"] = "application_raw_schema_guard"
            async for event in self._handle_error_tool_call(
                tool_call, result, state=ToolResultState.ERROR,
            ):
                yield event
        else:
            async for event in super()._execute_tool_call(tool_call, kept_rules):
                yield event
        # 单次调用的独立记录用于证实拒绝没有进入合成工具函数体。
        row["body_calls_after"] = len(self.fixture_tools.body_calls)
