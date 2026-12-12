"""离线检查真实 AgentScope 分发与审计反例，使用独立环境的标准库 unittest。"""

import asyncio
from copy import deepcopy
import unittest

from experiments.agentscope_lab.compare import audit, run_case
from experiments.fixture_tools import FixtureTools, load_fixture


class AgentScopeContractChecks(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.fixture = load_fixture()
        cls.runs = {}
        for case in cls.fixture["cases"]:
            for strict in (False, True):
                cls.runs[case["name"], strict] = asyncio.run(run_case(cls.fixture, case, strict=strict))

    def test_both_cases_use_real_framework_dispatch_and_propagate_every_result(self):
        for case in self.fixture["cases"]:
            for strict in (False, True):
                with self.subTest(case=case["name"], strict=strict):
                    run = self.runs[case["name"], strict]
                    checks = audit(run, self.fixture, case)
                    self.assertTrue(all(checks.values()), checks)
                    self.assertEqual(len(run["body_calls"]), 2)

    def test_native_zero_is_rejected_before_wrapper_and_gets_framework_error(self):
        run = self.runs["invalid_then_repair", False]
        errors = [e for e in run["events"] if e["type"] == "tool_result" and e["state"] == "error"]
        self.assertEqual(len(errors), 1)
        self.assertEqual(errors[0]["id"], "repair_log_01")
        self.assertIn("Input validation failed", errors[0]["result"])
        self.assertEqual([r["args"].get("max_lines") for r in run["wrapper_entries"]], [20, None])
        self.assertEqual(len(run["attempts"]), 2)

    def test_strict_guard_preserves_all_original_schema_boundaries(self):
        arguments = [
            {"service": "order-service", "max_lines": 0},
            {"service": "order-service", "max_lines": 51},
            {"service": "order-service", "max_lines": "20"},
            {"service": "order-service", "max_lines": True},
            {"service": "order-service"},
            {"service": "payment-service", "max_lines": 20},
            {"service": "order-service", "max_lines": 20, "invented": True},
        ]
        for args in arguments:
            with self.subTest(args=args):
                expected_error = FixtureTools(self.fixture)("read_log", args)
                case = {"name": "schema_boundary", "requests": [{
                    "id": "boundary_01", "name": "read_log", "args": args,
                    "expected_valid": False, "expected_error": expected_error,
                }], "expected_body_executions": 0}
                run = asyncio.run(run_case(self.fixture, case))
                checks = audit(run, self.fixture, case)
                self.assertTrue(all(checks.values()), checks)
                self.assertEqual(run["wrapper_entries"], [])
                self.assertEqual(run["body_calls"], [])

    def test_native_numeric_string_is_repaired_but_application_contract_rejects_it(self):
        case = {"name": "type_repair", "requests": [{
            "id": "type_01", "name": "read_log",
            "args": {"service": "order-service", "max_lines": "20"},
            "expected_valid": False,
        }], "expected_body_executions": 0}
        native = asyncio.run(run_case(self.fixture, case, strict=False))
        strict = asyncio.run(run_case(self.fixture, case))
        self.assertEqual(native["body_calls"], [{"name": "read_log", "args": {
            "service": "order-service", "max_lines": 20,
        }}])
        self.assertEqual(strict["body_calls"], [])

    def test_audit_rejects_wrong_result_id(self):
        case = self.fixture["cases"][1]
        run = deepcopy(self.runs[case["name"], True])
        next(e for e in run["events"] if e["type"] == "tool_result")["id"] = "wrong_id"
        checks = audit(run, self.fixture, case)
        self.assertFalse(checks["calls_have_unique_matching_results"])
        self.assertFalse(checks["native_events_match_audit_view"])

    def test_audit_detects_lost_changed_or_duplicate_error_in_next_native_input(self):
        case = self.fixture["cases"][1]
        for mutation in ("missing", "changed", "duplicate"):
            with self.subTest(mutation=mutation):
                run = deepcopy(self.runs[case["name"], True])
                msg = next(m for m in run["inputs"][1]["messages"] if m["role"] == "assistant")
                error = next(b for b in msg["content"] if b["type"] == "tool_result")
                if mutation == "missing":
                    msg["content"].remove(error)
                elif mutation == "changed":
                    error["output"] = "不是实际返回的错误"
                else:
                    msg["content"].append(deepcopy(error))
                checks = audit(run, self.fixture, case)
                self.assertTrue(checks["calls_have_unique_matching_results"])
                self.assertFalse(checks["all_results_visible_in_next_native_model_input"])
                self.assertTrue(checks["all_results_visible_in_next_formatted_model_input"])

    def test_audit_checks_formatted_request_separately_from_framework_memory(self):
        case = self.fixture["cases"][1]
        run = deepcopy(self.runs[case["name"], True])
        messages = run["inputs"][1]["formatted_messages"]
        messages[:] = [m for m in messages if m["role"] != "tool"]
        checks = audit(run, self.fixture, case)
        self.assertTrue(checks["all_results_visible_in_next_native_model_input"])
        self.assertFalse(checks["all_results_visible_in_next_formatted_model_input"])

    def test_accumulated_context_and_stream_final_message_are_distinct_in_pinned_sdk(self):
        run = self.runs["invalid_then_repair", True]
        self.assertEqual([b["type"] for b in run["final_message"]["content"]], ["text"])
        stored = run["state"]["context"][-1]
        self.assertEqual(stored["id"], run["final_message"]["id"])
        self.assertEqual(sum(b["type"] == "tool_result" for b in stored["content"]), 3)


if __name__ == "__main__":
    unittest.main()
