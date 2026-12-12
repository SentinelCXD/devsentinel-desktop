"""按共享 JSON 契约执行合成工具，分别记录校验尝试和函数体执行。"""

from copy import deepcopy
import json
from pathlib import Path
from runpy import run_path

from jsonschema import Draft202012Validator

# services.agent 的包入口会初始化生产 LLM 客户端。按文件加载同一纯函数模块，
# 使合成实验无需密钥、dotenv 或生产 MCP SDK，且不复制截断逻辑。
_truncate = run_path(str(Path(__file__).resolve().parents[1] / "services/agent/tools.py"))["_truncate"]

FIXTURE_PATH = Path(__file__).parent / "fixtures/readonly_tools_v1.json"
FIXTURE_PROMPT = "根据实际工具结果调查故障，保留错误和未确认项，不把静态源码等同于运行根因。"


def load_fixture(path: Path = FIXTURE_PATH) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


class FixtureTools:
    def __init__(self, fixture: dict):
        self.tools = {tool["name"]: deepcopy(tool) for tool in fixture["tools"]}
        self.attempts: list[dict] = []
        self.body_calls: list[dict] = []
        self.validators = {}
        for name, tool in self.tools.items():
            Draft202012Validator.check_schema(tool["input_schema"])
            self.validators[name] = Draft202012Validator(tool["input_schema"])

    def schemas(self) -> list[dict]:
        return [{"type": "function", "function": {
            "name": name, "description": tool["description"],
            "parameters": deepcopy(tool["input_schema"]),
        }} for name, tool in self.tools.items()]

    def _body(self, name: str, arguments: dict) -> str:
        """只有完成校验才进入此处，使未执行的证据不依赖错误文字。"""
        self.body_calls.append({"name": name, "args": deepcopy(arguments)})
        return self.tools[name]["fixed_result"]

    def __call__(self, name: str, arguments: dict) -> str:
        executed = False
        try:
            if name not in self.tools:
                result = f"[错误] 本 fixture 不提供工具: {name}"
            else:
                error = next(self.validators[name].iter_errors(arguments), None)
                if error is None:
                    result = self._body(name, arguments)
                    executed = True
                elif list(error.path) == ["max_lines"]:
                    spec = self.tools[name]["input_schema"]["properties"]["max_lines"]
                    result = (f"[错误] {name}.max_lines 必须为 {spec['minimum']} 到 "
                              f"{spec['maximum']} 的整数；本次未执行工具函数。")
                else:
                    result = f"[错误] {name} 参数校验失败: {error.message}；本次未执行工具函数。"
        except Exception as exc:
            result = f"[错误] 合成工具执行异常: {type(exc).__name__}"
        result = _truncate(result.splitlines(), max_lines=50)
        self.attempts.append({"name": name, "args": deepcopy(arguments),
                              "body_executed": executed, "result": result})
        return result
