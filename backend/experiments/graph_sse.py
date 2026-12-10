"""图内业务事件只走 custom，避免状态更新中的历史事件被再次展示。"""

from collections.abc import AsyncIterator, Callable
import json


async def graph_events(graph, state: dict, *, on_update: Callable | None = None,
                       on_state: Callable | None = None) -> AsyncIterator[dict]:
    """外层负责流的收尾；本实验图没有 interrupt 或写工具。"""
    try:
        async for mode, payload in graph.astream(
            state, stream_mode=["custom", "updates", "values"],
            config={"recursion_limit": 4 * state["max_steps"] + 4},
        ):
            if mode == "custom":
                yield payload
            elif mode == "updates" and on_update is not None:
                on_update(payload)
            elif mode == "values" and on_state is not None:
                on_state(payload)
    except Exception as exc:
        yield {"type": "error", "code": "graph_failed",
               "message": f"图执行失败：{type(exc).__name__}: {exc}", "retryable": False}
    # 取消不捕获，不在 finally 中 yield，避免断线后伪造正常收尾。
    yield {"type": "done"}


def encode_sse(event: dict) -> str:
    """沿用现有 data JSON 帧，前端无需识别额外的事件包装。"""
    return f"data: {json.dumps(event, ensure_ascii=False)}\n\n"
