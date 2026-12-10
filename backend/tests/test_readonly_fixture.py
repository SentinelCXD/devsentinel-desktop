"""跨语言 fixture 必须自洽，避免适配器各自解释不同的工具契约。"""

import json
from pathlib import Path

import pytest

jsonschema = pytest.importorskip("jsonschema")

FIXTURE_PATH = Path(__file__).resolve().parents[1] / "experiments/fixtures/readonly_tools_v1.json"


def test_shared_fixture_schemas_requests_and_execution_counts_agree():
    fixture = json.loads(FIXTURE_PATH.read_text(encoding="utf-8"))
    tools = {tool["name"]: tool for tool in fixture["tools"]}
    assert set(tools) == {"read_log", "search_code"}
    assert len(tools) == len(fixture["tools"]) == 2
    for tool in tools.values():
        jsonschema.Draft202012Validator.check_schema(tool["input_schema"])
        assert isinstance(tool["fixed_result"], str)
        assert 0 < len(tool["fixed_result"]) < 4000
        assert len(tool["fixed_result"].splitlines()) == 1

    ids = set()
    invalid = []
    assert {case["name"] for case in fixture["cases"]} == {"success", "invalid_then_repair"}
    for case in fixture["cases"]:
        valid_count = 0
        for request in case["requests"]:
            assert request["id"] not in ids
            ids.add(request["id"])
            validator = jsonschema.Draft202012Validator(tools[request["name"]]["input_schema"])
            valid = validator.is_valid(request["args"])
            assert valid == request["expected_valid"]
            valid_count += valid
            if not valid:
                invalid.append(request)
                assert request["expected_error"].startswith("[错误]")
        assert valid_count == case["expected_body_executions"]
    assert len(invalid) == 1
    assert invalid[0]["args"]["max_lines"] == 0


@pytest.mark.parametrize("arguments", [
    {"service": "order-service", "max_lines": 0},
    {"service": "order-service", "max_lines": 51},
    {"service": "order-service", "max_lines": "20"},
    {"service": "order-service", "max_lines": True},
    {"service": "order-service"},
    {"service": "payment-service", "max_lines": 20},
    {"service": "order-service", "max_lines": 20, "invented": True},
])
def test_log_contract_rejects_values_that_adapters_must_not_silently_coerce(arguments):
    fixture = json.loads(FIXTURE_PATH.read_text(encoding="utf-8"))
    schema = next(tool["input_schema"] for tool in fixture["tools"] if tool["name"] == "read_log")
    assert not jsonschema.Draft202012Validator(schema).is_valid(arguments)
