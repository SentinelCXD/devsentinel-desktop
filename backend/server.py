import json
# 引入Python的异步库和FastAPI框架   
import asyncio
# 引入FastAPI框架  创建 Web API 服务
from contextlib import aclosing, asynccontextmanager
from fastapi import FastAPI
# 引入跨域中间件  允许前端访问后端API
from fastapi.middleware.cors import CORSMiddleware
# 引入StreamingResponse  用于流式响应，把响应内容分段发送，而不是等全部内容生成后才一次性返回
from fastapi.responses import StreamingResponse
from starlette.types import Send

# 引入Pydantic BaseModel  用于数据验证和序列化
from pydantic import BaseModel, ConfigDict, Field, field_validator
# 引入HTTPException  用于非流式接口返回带状态码的错误
from fastapi import HTTPException
# 引入LLM模块，对应 backend/services/llm/（包），实际执行的是其中的 __init__.py
# 等价于 js 中的 import * as llm from './services/llm'
from services import llm
# 引入错误分类层：LLMError 用于按类型捕获，translate 用于兜底未知异常
from services.llm.errors import LLMError, translate
# 引入 MCP Client：启动时按配置连接 MCP Server，shutdown 时关闭
from services.mcp import manager as mcp_manager

# 引入智能体模块
from services.agent import diagnose_workflow, agent_loop
from services.agent.investigation import investigate
from services.agent.incident import IncidentContext
# 人工审批：agent_loop 挂起时的唤醒入口
from services.agent.loop import resolve_approval
from services.agent.knowledge_api import router as knowledge_router
from services.agent.source_store import (
    MAX_SOURCE_BYTES,
    register_sources,
    source_ids_for_investigation,
)

# 引入LLM模型
from services.llm.models import FaultInfo


# | Python                      | JS                              | 使用方式              |
# |-----------------------------|---------------------------------|-----------------------|
# | `from services import llm`  | `import * as llm from './services/llm'` | `llm.chat()`          |
# | `from services.llm import chat` | `import { chat } from './services/llm'` | `chat()`              |
# | `import services.llm`       | `import './services/llm'` + 路径访问 | `services.llm.chat()` |
# | `from services import llm as l` | `import * as l from './services/llm'` | `l.chat()`            |


# MCP server 连接随应用生命周期：启动时连接，关闭时断开
@asynccontextmanager
async def lifespan(app: FastAPI):
    await mcp_manager.connect_all()
    yield
    await mcp_manager.close_all()


# 创建FastAPI应用实例，并设置标题为"DevSentinel Backend API"
app = FastAPI(title="DevSentinel Backend API", lifespan=lifespan)
app.include_router(knowledge_router)

app.add_middleware(
    # 添加跨域中间件  允许前端访问后端API
    CORSMiddleware,
    # 允许所有来源的请求  允许前端访问后端API
    allow_origins=["*"],
    # 允许携带凭证  允许前端访问后端API
    allow_credentials=True,
    # 允许所有HTTP方法  允许前端访问后端API
    allow_methods=["*"],
    # 允许所有HTTP头  允许前端访问后端API
    allow_headers=["*"],
)

# mock 流式响应
async def fake_agent_stream(prompt: str):
    response = f"【DevSentinel Agent】收到故障诊断请求：'{prompt}'。\n正在扫描本地 Git Commit 记录与系统日志...\n排查结论：检测到数据库连接池溢出，建议检查 Connection Limit 配置。"
    for char in response:
        # 使用yield关键字将每个字符作为数据流发送给客户端
        yield f"data: {char}\n\n"
        # 异步等待0.03秒，模拟处理时间，避免阻塞事件循环
        await asyncio.sleep(0.03)


# 定义一个GET请求的路由，路径为"/api/agent/diagnose"，用于处理故障诊断请求
@app.get("/api/agent/diagnose")
async def diagnose(prompt: str):
    # 返回StreamingResponse对象，将fake_agent_stream生成的流式响应发送给客户端，媒体类型为"text/event-stream"
    return StreamingResponse(fake_agent_stream(prompt), media_type="text/event-stream")


class ChatRequest(BaseModel):
    messages: list[dict]
    collaboration: bool = False
    # 故障注入：联调前端错误态用。传 "rate_limit" 等 code 就直接返回对应错误，
    # 不用真把 DeepSeek 打挂
    mock_error: str | None = None
    stop: str | list[str] | None = None


class SourceAttachment(BaseModel):
    """用户明确选择并交给本机调查的单个 UTF-8 文本来源。"""

    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=255, description="文件名，仅用于展示，不是可执行路径")
    content: str = Field(description="文件 UTF-8 文本内容，服务端按字节和行数再次限制")

    @field_validator("content")
    @classmethod
    def validate_content(cls, value: str) -> str:
        if "\x00" in value:
            raise ValueError("文件内容不能包含 NUL 字符")
        try:
            size = len(value.encode("utf-8"))
        except UnicodeEncodeError as exc:
            raise ValueError("文件内容包含无法编码的字符") from exc
        if size > MAX_SOURCE_BYTES:
            raise ValueError(f"单个文件不能超过 {MAX_SOURCE_BYTES // (1024 * 1024)} MiB")
        return value


class DiagnosisRequest(ChatRequest):
    incident_context: IncidentContext | None = None
    sources: list[SourceAttachment] = Field(
        default_factory=list,
        max_length=4,
        description="本次调查用户明确选择的日志文件；后续追问沿用已绑定来源。",
    )


# DeepSeek 流式响应
async def deepseek_sse_stream(req: ChatRequest):
    # ① 故障注入：伪造一个 error 事件 + [DONE]，走的协议和真实路径完全一致，
    #    前端拿到的数据结构没区别，可以放心联调 UI
    if req.mock_error:
        fake_err = {
            "type": "error",
            "code": req.mock_error,
            "message": f"模拟错误：{req.mock_error}",
            "retryable": True,
        }
        # 发送错误事件
        yield f"data: {json.dumps(fake_err, ensure_ascii=False)}\n\n"
        # yield "data: [DONE]\n\n"
        # DONE 事件化，保持与前端一致的事件类型
        yield f"data: {json.dumps({'type': 'done'}, ensure_ascii=False)}\n\n"
        return

    # ② 正常路径：把 llm.chat_stream 吐出的事件原样包成 SSE 转发。
    #    注意 stream.py 内部已经把 SDK 异常翻译成了 error 事件，正常不会走到 except；
    #    这层兜底防的是 stream.py 自己的 bug 等漏网异常——SSE 永远正常收尾，不裸断
    try:
        async for event in llm.chat_stream(req.messages, stop=req.stop):
            yield f"data: {json.dumps(event, ensure_ascii=False)}\n\n"
    except Exception as e:
        yield f"data: {json.dumps({'type': 'error', **translate(e).to_dict()}, ensure_ascii=False)}\n\n"
    # 结束标记：让前端知道流结束了
    # yield "data: [DONE]\n\n"
    # DONE 事件化，保持与前端一致的事件类型
    yield f"data: {json.dumps({'type': 'done'}, ensure_ascii=False)}\n\n"


# 真实调用 DeepSeek 的流式接口。用法和 /api/agent/diagnose 一样，只是内容由模型生成。
@app.post("/api/agent/chat")
async def chat(req: ChatRequest):
    return StreamingResponse(deepseek_sse_stream(req), media_type="text/event-stream")


# 非流式接口：和流式接口用同一个请求体，只是返回方式不同（JSON vs SSE）
@app.post("/api/agent/chat_once")
async def chat_once(req: ChatRequest):
    # 故障注入：非流式走 HTTP 状态码 + detail body，前端用 res.ok 分支处理
    if req.mock_error:
        raise HTTPException(status_code=500, detail={
            "code": req.mock_error,
            "message": f"模拟错误：{req.mock_error}",
            "retryable": True,
        })
    try:
        result = await llm.chat(req.messages)
    except LLMError as e:
        # LLMError 自带 http_status 和 to_dict()，一一映射成 HTTP 错误
        raise HTTPException(status_code=e.http_status, detail=e.to_dict())
    return {"answer": result["content"], "usage": result["usage"]}


# 结构化输出接口：模型返回 JSON → Pydantic 校验 → 失败重试，返回结构化数据
@app.post("/api/agent/diagnose_structured")
async def diagnose_structured(req: ChatRequest):
    try:
        result = await llm.chat_structured(req.messages)
    except Exception as e:
        # Pydantic 校验失败（重试用尽）或翻译后的 LLMError
        raise HTTPException(status_code=500, detail={
            "code": "structured_output_failed",
            "message": str(e),
            "retryable": True,
        })
    return {"data": result["data"], "usage": result["usage"]}

@app.post("/api/agent/extract_fault")
async def extract_fault(req: ChatRequest):
    try:
        result = await llm.chat_structured(
            req.messages,
            schema=FaultInfo,          # ← 同一个管道，换契约
            system_prompt="你是故障信息提取助手，将用户粘贴的报错信息提取为 JSON 结构化数据",
        )
    except Exception as e:
        raise HTTPException(status_code=500, detail={
            "code": "extract_failed",
            "message": str(e),
            "retryable": True,
        })
    return {"data": result["data"], "usage": result["usage"]}


# 值班助手 v0：固定工作流（提取 → grep 日志 → 总结），SSE 流式返回每步事件
@app.post("/api/agent/diagnose_workflow")
async def diagnose_wf(req: ChatRequest):
    # 取 messages 里最后一条 user 消息作为输入
    user_input = next((m["content"] for m in reversed(req.messages) if m.get("role") == "user"), "")

    async def gen():
        try:
            async for event in diagnose_workflow(user_input):
                yield f"data: {json.dumps(event, ensure_ascii=False)}\n\n"
        except Exception as e:
            yield f"data: {json.dumps({'type': 'error', **translate(e).to_dict()}, ensure_ascii=False)}\n\n"
        yield f"data: {json.dumps({'type': 'done'}, ensure_ascii=False)}\n\n"

    return StreamingResponse(gen(), media_type="text/event-stream")


class _AgentStreamResponse(StreamingResponse):
    async def stream_response(self, send: Send) -> None:
        # 发送 SSE 时断线也要结束本轮记录，才能继续同一调查。
        async with aclosing(self.body_iterator):
            await super().stream_response(send)


# 手写 Agent 循环：模型自主决定调工具/何时停止，SSE 流式推送每步事件
@app.post("/api/agent/diagnose_agent")
async def diagnose_agent(req: DiagnosisRequest):
    # 审批流联调（mock_error="approval"）：跳过 LLM 的随机性，确定性触发一次
    # draft_ticket 审批。挂起/唤醒走的是真实机制（create_approval Future +
    # /api/agent/approve），前端弹窗→决议→observation 回传全链路可测
    if req.mock_error == "approval":
        return StreamingResponse(mock_approval_stream(), media_type="text/event-stream")

    message = next((m for m in reversed(req.messages) if m.get("role") == "user"), {"content": ""})
    user_input = message["content"]
    incident_context = getattr(req, "incident_context", None)
    uploaded_sources = getattr(req, "sources", ())

    async def gen():
        try:
            metadata = message.get("investigation")
            valid_metadata = False
            source_owner = None
            if isinstance(metadata, dict):
                from uuid import UUID

                try:
                    investigation_uuid = UUID(str(metadata.get("id")))
                    turn_uuid = UUID(str(metadata.get("turn_id")))
                    valid_metadata = investigation_uuid.version == 4 and turn_uuid.version == 4
                    if valid_metadata:
                        source_owner = str(investigation_uuid)
                except (AttributeError, ValueError):
                    valid_metadata = False

            if uploaded_sources and isinstance(metadata, dict) and not valid_metadata:
                # 不为无效调查标识写入孤立来源，调查本身仍返回原有 invalid 错误。
                source_ids = ()
            elif source_owner is None and (req.collaboration or incident_context is not None or uploaded_sources):
                from uuid import uuid4

                source_owner = str(uuid4())

            if source_owner is not None and uploaded_sources:
                register_sources(
                    source_owner,
                    [source.model_dump() for source in uploaded_sources],
                )
            if source_owner is not None:
                source_ids = source_ids_for_investigation(source_owner)
            else:
                source_ids = ()

            if "investigation" in message:
                events = investigate(user_input, message["investigation"], collaboration=req.collaboration,
                                     incident_context=incident_context, source_ids=source_ids)
            elif req.collaboration:
                from uuid import uuid4
                from services.agent.orchestrator import run_diagnosis

                ident = source_owner or str(uuid4())
                events = run_diagnosis(
                    user_input,
                    investigation_id=ident,
                    run_id=ident,
                    incident_context=incident_context,
                    source_ids=source_ids,
                )
            elif incident_context is not None:
                from uuid import uuid4

                ident = source_owner or str(uuid4())
                events = investigate(user_input, {"id": ident, "turn_id": ident},
                                     incident_context=incident_context, source_ids=source_ids)
            elif uploaded_sources:
                from uuid import uuid4

                ident = source_owner or str(uuid4())
                events = investigate(
                    user_input,
                    {"id": ident, "turn_id": ident},
                    collaboration=False,
                    source_ids=source_ids,
                )
            else:
                events = agent_loop(user_input)
            async with aclosing(events):
                async for event in events:
                    yield f"data: {json.dumps(event, ensure_ascii=False)}\n\n"
        except Exception as e:
            error = (
                {"type": "error", "code": "source_invalid", "message": str(e), "retryable": False}
                if isinstance(e, ValueError)
                else {"type": "error", **translate(e).to_dict()}
            )
            yield f"data: {json.dumps(error, ensure_ascii=False)}\n\n"
        yield f"data: {json.dumps({'type': 'done'}, ensure_ascii=False)}\n\n"

    return _AgentStreamResponse(gen(), media_type="text/event-stream")


async def mock_approval_stream():
    """审批流联调专用：伪造一次 write 级 draft_ticket 调用走完整审批协议。

    事件序列与真实 agent_loop 完全一致：
    step → tool_call → approval_required（挂起）→ [决议] → tool_result → content → done。
    批准 → 模拟执行成功的 observation；拒绝/超时 → 与真实拒绝相同的错误 observation。
    """
    from services.agent.loop import create_approval, await_approval

    ticket_args = {
        "title": "【联调】订单服务 503 演练工单",
        "severity": "high",
        "root_cause": "联调注入：不消耗 LLM，用于验证审批弹窗→决议→回传链路",
        "suggested_fix": "在弹窗上点「批准执行」或「拒绝」，观察时间线状态流转",
    }
    tc_id = "mock_tc_draft_ticket"

    yield f"data: {json.dumps({'type': 'step', 'name': 'round_1', 'label': '第 1 轮思考'}, ensure_ascii=False)}\n\n"
    yield f"data: {json.dumps({'type': 'tool_call', 'name': 'draft_ticket', 'args': json.dumps(ticket_args, ensure_ascii=False), 'id': tc_id}, ensure_ascii=False)}\n\n"

    evt, fut = create_approval("draft_ticket", ticket_args, "write", tool_call_id=tc_id)
    yield f"data: {json.dumps(evt, ensure_ascii=False)}\n\n"
    approved = await await_approval(fut, evt["approval_id"])

    if approved:
        result = "[工单已创建] mock_联调工单.md（联调注入，未真正落盘）"
        text = "[联调] 已批准：draft_ticket 执行成功，observation 已回传。"
    else:
        result = "[错误] 工具 draft_ticket（write 级）未获用户批准，已跳过执行。请改用只读工具排查，或基于已有信息直接给结论。"
        text = "[联调] 已拒绝：错误 observation 已回传，时间线上该工具应显示为失败。"

    yield f"data: {json.dumps({'type': 'tool_result', 'name': 'draft_ticket', 'result': result, 'id': tc_id}, ensure_ascii=False)}\n\n"
    yield f"data: {json.dumps({'type': 'content', 'text': text}, ensure_ascii=False)}\n\n"
    yield f"data: {json.dumps({'type': 'done'}, ensure_ascii=False)}\n\n"


# 人工审批端点：前端拿到 approval_required 事件后，用户点批准/拒绝调这里。
# resolve_approval 往挂起的 Future 写结果，agent_loop 随即恢复执行。
class ApprovalRequest(BaseModel):
    approval_id: str
    approved: bool


@app.post("/api/agent/approve")
async def approve(req: ApprovalRequest):
    if not resolve_approval(req.approval_id, req.approved):
        # 已处理/不存在/已超时——幂等返回 404，前端不用特殊处理
        raise HTTPException(status_code=404, detail="approval not found or already resolved")
    return {"ok": True}


if __name__ == "__main__":
    # 使用uvicorn运行FastAPI应用，监听本地
    import uvicorn
    uvicorn.run(app, host="127.0.0.1", port=8000)
