"""复用既有靶场源码，区分缓存零值与未命中；不执行订单写入。"""

from hashlib import sha256
import importlib.util
import json
from pathlib import Path
import subprocess
from unittest.mock import patch

LAB = Path(__file__).resolve().parents[1] / "fault_lab"


def load_module(name: str):
    path = LAB / "order-service/src" / f"{name}.py"
    spec = importlib.util.spec_from_file_location(f"zero_price_fixture_{name}", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def check() -> dict:
    cache, pricing = load_module("cache"), load_module("pricing")
    with patch.object(cache.time, "time", return_value=1000.0):
        cache.set_price(1, 0.0)
        cached = cache.get_price(1)
    zero = pricing.unit_price(1, lambda _: cached)
    missing = pricing.unit_price(1, lambda _: None)
    positive = pricing.unit_price(1, lambda _: 12.0)
    total = pricing.total_price(1, 1, zero)
    lines = [
        f"synthetic replay_id=req-zero-1 service=order-service event=cache_hit item=1 price={cached:.2f}",
        f"synthetic replay_id=req-zero-1 service=order-service event=pricing_result item=1 qty=1 unit={zero:.2f} total={total:.2f}",
        f"synthetic replay_id=req-miss-1 service=order-service event=pricing_result item=1 lookup=None unit={missing:.2f}",
        f"synthetic replay_id=req-positive-1 service=order-service event=pricing_result item=1 lookup=12.00 unit={positive:.2f}",
        "synthetic service=order-service event=replay_scope scope=cache_and_pricing_only http_request_executed=false",
    ]
    original = subprocess.check_output(
        ["git", "-C", str(LAB / "order-service"), "show", "6006fe7:src/pricing.py"], text=True,
    )
    checks = {"cache_preserves_zero": cached == 0.0,
              "zero_incorrectly_falls_back": zero == missing == 99.0,
              "positive_preserved": positive == 12.0,
              "discounted_total_matches": total == 89.1,
              "commit_contains_fault": "db_lookup(item_id) or BASE_PRICES.get" in original,
              "log_matches_actual_replay": (LAB / "logs/06-zero-price-fallback.log").read_text() == "\n".join(lines) + "\n",
              "entry_has_nonpositive_guard": "if unit <= 0:" in (LAB / "order-service/src/server.py").read_text()}
    return {"scope": "隔离 cache/pricing 函数回放；无 HTTP 请求、模型请求或订单写入",
            "scenario": "06-zero-price-fallback", "fault_commit": "6006fe7",
            "observed": {"cached": cached, "zero_lookup_unit": zero, "missing_lookup_unit": missing,
                         "positive_lookup_unit": positive, "zero_lookup_total": total},
            "sources": {name: sha256((LAB / "order-service/src" / name).read_bytes()).hexdigest()
                        for name in ("cache.py", "pricing.py", "server.py")},
            "checks": checks}


if __name__ == "__main__":
    result = check()
    print(json.dumps(result, ensure_ascii=False, indent=2))
    raise SystemExit(0 if all(result["checks"].values()) else 1)
