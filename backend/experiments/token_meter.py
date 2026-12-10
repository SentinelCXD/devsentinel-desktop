"""在 SDK 请求边界记账，使结构化重试和总结都计入实验预算。"""

from copy import deepcopy
import time


class TokenBudgetReached(RuntimeError):
    pass


class UsageUnavailable(RuntimeError):
    pass


class TokenMeter:
    def __init__(self, create, budget: int, max_output_tokens: int = 800):
        if budget <= 0 or max_output_tokens <= 0:
            raise ValueError("预算和单次输出上限必须为正数")
        self.create = create
        self.budget = budget
        self.max_output_tokens = max_output_tokens
        self.known_total = 0
        self.usage_complete = True
        self.stage = "chat"
        self.calls: list[dict] = []

    async def __call__(self, **kwargs):
        if not self.usage_complete:
            raise UsageUnavailable("有请求的用量未知，停止继续请求，不能将其记为零")
        if self.known_total >= self.budget:
            raise TokenBudgetReached("已达到共同软预算，停止后续模型请求")
        kwargs = {**kwargs, "temperature": 0.0, "max_tokens": self.max_output_tokens}
        row = {"stage": self.stage, "request": deepcopy(kwargs)}
        self.calls.append(row)
        started = time.perf_counter()
        try:
            response = await self.create(**kwargs)
        except BaseException as exc:
            self.usage_complete = False
            row.update(error=type(exc).__name__, usage=None)
            raise
        finally:
            row["seconds"] = time.perf_counter() - started
        usage = response.usage
        total = getattr(usage, "total_tokens", None)
        row["usage"] = {name: getattr(usage, name, None) for name in (
            "prompt_tokens", "completion_tokens", "total_tokens")}
        if hasattr(response, "model_dump"):
            row["response"] = response.model_dump(mode="json")
        if not isinstance(total, int) or isinstance(total, bool) or total < 0:
            self.usage_complete = False
            raise UsageUnavailable("响应没有有效 total_tokens，不能完成成本比较")
        self.known_total += total
        return response

    def summary(self) -> dict:
        return {"token_budget": self.budget, "known_total_tokens": self.known_total,
                "total_tokens": self.known_total if self.usage_complete else None,
                "usage_complete": self.usage_complete,
                "budget_reached": self.known_total >= self.budget,
                "overshoot_tokens": max(0, self.known_total - self.budget),
                "sdk_requests": len(self.calls),
                "policy": "每次响应立即累计；达到阈值后禁止下一次请求；当前响应仍可被消费"}
