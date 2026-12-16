"""核对八个场景的材料和隔离机制，不把合成回放当作模型诊断评测。"""

import argparse
import ast
from hashlib import sha256
import json
import logging
from pathlib import Path
import re
import subprocess
from types import ModuleType
from unittest.mock import patch

from eval.run_baseline import read_field

LAB = Path(__file__).resolve().parents[1] / "fault_lab"
PROBES = {
    "pool-exhausted": ("db", "POOL_MAX = 1", "acquire connection timeout"),
    "zero-price-orders": ("pricing", "3: 0.0", "total=0.00"),
    "request-hang": ("db", "while True:", "stock"),
    "silent-logs": ("server", "level=logging.ERROR", "INFO"),
    "false-out-of-stock": ("db", "if stock >= qty:", "cache hit"),
    "zero-price-fallback": ("pricing", "db_lookup(item_id) or BASE_PRICES.get", "unit=99.00"),
    "inventory-timeout": ("inventory_client", "REQUEST_TIMEOUT_SECONDS = 0.05", "result=timeout"),
    "stale-price-cache": ("cache", "TTL = 30000.0", "elapsed_seconds=60 result=hit"),
}


def git_source(repo: Path, commit: str, name: str) -> str:
    return subprocess.check_output(
        ["git", "-C", str(repo), "show", f"{commit}:src/{name}.py"], text=True, timeout=10,
    )


def load(source: str) -> ModuleType:
    module = ModuleType("isolated_fault_replay")
    exec(compile(source, "<git snapshot>", "exec"), module.__dict__)
    return module


def replay_log(ident: str, observed: dict) -> str | None:
    """新增日志必须对应函数回放结果，不能只靠关键词凑齐材料。"""
    o = observed
    if ident == "inventory-timeout":
        return (
            f"synthetic replay_id=inventory-200 service=order-service scope=isolated_inventory_client response_ms={o['response_ms']} timeout_ms={o['fault_timeout_ms']:g} result={o['fault']} error=inventory_request_timeout\n"
            f"synthetic replay_id=inventory-200-control service=order-service response_ms={o['response_ms']} timeout_ms={o['parent_timeout_ms']:g} result=success stock={o['control']} only_change=timeout_budget\n"
            f"synthetic replay_id=inventory-fast service=order-service response_ms=10 timeout_ms={o['fault_timeout_ms']:g} result=success stock={o['fast']}\n"
            "synthetic service=order-service event=replay_scope network_executed=false pool_acquire_executed=false http_request_executed=false\n"
        )
    if ident == "stale-price-cache":
        return (
            f"synthetic replay_id=cache-old-price service=order-service item=1 event=cache_set at_seconds=1000 price=99.00 effective_ttl_seconds={o['fault_ttl_seconds']:g} expires_at_seconds={1000 + o['fault_ttl_seconds']:g}\n"
            f"synthetic replay_id=cache-old-price service=order-service item=1 event=cache_read at_seconds=1060 elapsed_seconds=60 result=hit price={o['fault_at_60s']:.2f}\n"
            f"synthetic replay_id=cache-control service=order-service item=1 event=cache_read at_seconds=1060 elapsed_seconds=60 effective_ttl_seconds={o['parent_ttl_seconds']:g} result=miss only_change=TTL\n"
            "synthetic service=order-service event=replay_scope scope=cache_only http_request_executed=false\n"
        )
    return None


def replay(ident: str, source: str, parent_source: str) -> tuple[dict, dict]:
    """只执行目标机制；不启动会叠加库存、重试及日志故障的HTTP服务。"""
    if ident == "silent-logs":
        def info_enabled(text):
            call = next(n for n in ast.walk(ast.parse(text)) if isinstance(n, ast.Call)
                        and ast.unparse(n.func) == "logging.basicConfig")
            level = next(k.value.attr for k in call.keywords if k.arg == "level")
            return logging.Logger("isolated", getattr(logging, level)).isEnabledFor(logging.INFO)
        observed = {"fault_info_enabled": info_enabled(source), "parent_info_enabled": info_enabled(parent_source)}
        return observed, {"level_change_suppresses_info": not observed["fault_info_enabled"] and observed["parent_info_enabled"]}

    module = load(source)
    try:
        if ident == "pool-exhausted":
            def acquire(limit):
                module.POOL_MAX, module._active = limit, 1
                with patch.object(module.time, "time", side_effect=[0.0, 0.0, 1.0]), \
                        patch.object(module.time, "sleep"), patch.object(module.log, "error"):
                    return module.acquire()
            parent = load(parent_source)
            try:
                observed = {"occupied": 1, "fault_limit": module.POOL_MAX, "parent_limit": parent.POOL_MAX,
                            "fault_acquired": acquire(module.POOL_MAX), "control_acquired": acquire(parent.POOL_MAX)}
            finally:
                parent._conn.close()
            return observed, {"only_larger_pool_admits_waiter": observed["fault_limit"] == 1 and observed["parent_limit"] == 10
                              and not observed["fault_acquired"] and observed["control_acquired"]}
        if ident == "zero-price-orders":
            observed = {"fault_total": module.total_price(3, 1, 9.9), "parent_total": load(parent_source).total_price(3, 1, 9.9)}
            return observed, {"discount_change_zeroes_total": observed == {"fault_total": 0.0, "parent_total": 7.92}}
        if ident == "request-hang":
            class StopReplay(BaseException):
                pass
            attempts = []
            def fail(*args):
                if len(attempts) == 3:
                    raise StopReplay()
                attempts.append("insert failed")
                raise RuntimeError("synthetic insert failure")
            module._insert_once = fail
            stopped_by_guard = False
            with patch.object(module.log, "warning") as warnings:
                try:
                    module.insert_order(1, 1, 99.0)
                except StopReplay:
                    stopped_by_guard = True
            function = next(n for n in ast.parse(source).body if isinstance(n, ast.FunctionDef) and n.name == "insert_order")
            loop = function.body[0]
            observed = {"observed_failures": len(attempts), "retry_warnings": warnings.call_count, "stopped_by_replay_guard": stopped_by_guard}
            return observed, {"unbounded_loop": isinstance(loop, ast.While) and isinstance(loop.test, ast.Constant) and loop.test.value is True,
                              "exceptions_retried_without_backoff": stopped_by_guard and warnings.call_count == 3 and "sleep" not in ast.unparse(function)}
        if ident == "false-out-of-stock":
            parent = load(parent_source)
            try:
                observed = {"fault": [module.dec_stock(3, qty) for qty in (1, 5, 6)],
                            "parent": [parent.dec_stock(3, qty) for qty in (1, 5, 6)]}
            finally:
                parent._conn.close()
            return observed, {"stock_boundary_reversed": observed == {"fault": [False, False, True], "parent": [True, True, False]}}
        if ident == "zero-price-fallback":
            observed = {"none": module.unit_price(1, lambda _: None), "zero": module.unit_price(1, lambda _: 0.0),
                        "positive": module.unit_price(1, lambda _: 12.0)}
            return observed, {"zero_confused_with_missing": observed == {"none": 99.0, "zero": 99.0, "positive": 12.0}}
        if ident == "inventory-timeout":
            def request(client, response_seconds):
                def transport(item, timeout):
                    if response_seconds > timeout:
                        raise TimeoutError("synthetic inventory request timeout")
                    return 100
                try:
                    return client.fetch_stock(1, transport)
                except TimeoutError:
                    return "timeout"
            parent = load(parent_source)
            observed = {"response_ms": 200, "fault_timeout_ms": module.REQUEST_TIMEOUT_SECONDS * 1000,
                        "parent_timeout_ms": parent.REQUEST_TIMEOUT_SECONDS * 1000,
                        "fault": request(module, 0.2), "control": request(parent, 0.2), "fast": request(module, 0.01)}
            return observed, {"only_timeout_budget_changed": observed == {"response_ms": 200, "fault_timeout_ms": 50,
                              "parent_timeout_ms": 500, "fault": "timeout", "control": 100, "fast": 100}}
        if ident == "stale-price-cache":
            def read_at(client, at):
                with patch.object(client.time, "time", return_value=1000.0):
                    client.set_price(1, 99.0)
                with patch.object(client.time, "time", return_value=at):
                    return client.get_price(1)
            parent = load(parent_source)
            observed = {"fault_ttl_seconds": module.TTL, "parent_ttl_seconds": parent.TTL,
                        "fault_at_60s": read_at(module, 1060), "parent_at_29s": read_at(parent, 1029),
                        "parent_at_30s": read_at(parent, 1030), "parent_at_60s": read_at(parent, 1060)}
            return observed, {"ttl_unit_regression": observed == {"fault_ttl_seconds": 30000.0, "parent_ttl_seconds": 30.0,
                              "fault_at_60s": 99.0, "parent_at_29s": 99.0, "parent_at_30s": None, "parent_at_60s": None}}
        raise ValueError(f"没有对应的回放: {ident}")
    finally:
        if hasattr(module, "_conn"):
            module._conn.close()


def check(lab: Path = LAB, repo: Path | None = None) -> dict:
    repo = repo or lab / "order-service"
    results, seen = [], set()
    for path in sorted((lab / "scenarios").glob("*.yaml")):
        try:
            ident = read_field(path, "id")
            seen.add(ident)
            name, pattern, log_pattern = PROBES[ident]
            commit_parts = read_field(path, "fault_commit").split()
            commit = commit_parts[0] if commit_parts else ""
            if not re.fullmatch(r"[0-9a-f]{7,40}", commit):
                raise ValueError("fault_commit必须为提交哈希")
            source = git_source(repo, commit, name)
            # 原始提交没有父快照，第6例直接验证None/零值/正数三个输入。
            parent_source = "" if ident == "zero-price-fallback" else git_source(repo, f"{commit}^", name)
            observed, checks = replay(ident, source, parent_source)
            code = read_field(path, "  code")
            log = (lab / read_field(path, "log_file")).read_text()
            checks.update({
                "required_metadata": all(read_field(path, key) for key in
                    ("title", "symptom", "root_cause", "suggested_fix", "expected_path", "replay_scope", "reproduce", "  log_pattern")),
                "source_evidence": f"src/{name}.py" in code and pattern in source,
                "current_source_contains_fault": pattern in (repo / "src" / f"{name}.py").read_text(),
                "synthetic_log_contains_observation": log_pattern in log,
            })
            expected_log = replay_log(ident, observed)
            if expected_log is not None:
                checks["log_matches_actual_replay"] = log == expected_log
            results.append({"scenario": path.stem, "fault_commit": commit, "source": f"src/{name}.py",
                            "source_sha256": sha256(source.encode()).hexdigest(), "observed": observed,
                            "checks": checks, "passed": all(checks.values())})
        except (KeyError, ValueError, OSError, subprocess.SubprocessError) as exc:
            results.append({"scenario": path.stem, "passed": False, "error": str(exc)})
    complete = len(results) == len(PROBES) and seen == set(PROBES)
    return {"scope": "合成材料与隔离函数/配置回放；无HTTP、真实网络、模型请求或真实订单写入。DB仅内存种子；03由观察器终止，04仅解析配置。",
            "scenario_count": len(results), "catalog_complete": complete,
            "passed": complete and all(row["passed"] for row in results), "scenarios": results}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", type=Path, help="可指定从bundle恢复的临时仓库")
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    result = check(repo=args.repo)
    output = json.dumps(result, ensure_ascii=False, indent=2) + "\n"
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(output, encoding="utf-8")
    print(output, end="")
    raise SystemExit(0 if result["passed"] else 1)
