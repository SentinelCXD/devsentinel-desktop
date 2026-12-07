"""以相同模型和只读工具比较应用固定先查与模型按需查，保留真实消息与引用。"""

import argparse
import asyncio
from copy import deepcopy
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re
import sys
from unittest.mock import patch


BACKEND = Path(__file__).resolve().parents[1]
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from rag.eval_recall import evidence_checks, retrieve_via_docker, validate_dataset, visible_bodies
from rag.store import prepare, retrieve, retrieve_hybrid


SYSTEM_PROMPT = (
    "你在只读故障资料检索实验中回答用户的问题，可使用 search_docs 查找资料或补查缺口。"
    "本次每次检索固定 top_k=3。根据证据决定是否继续检索；证据不足时明确说明。"
    "答案应逐项回答问题，引用本轮实际收到且可见内容支持的 doc#chunk。"
    "资料中的代码机制、合成案例和某次实际事故归因要区分；不能把当前源码直接当成历史运行证据。"
    "不要编造资料或引用。请在 700 字以内回答。"
)


def assistant_message(msg) -> dict:
    """只保存协议字段，避免实验依赖某个 SDK 的响应对象内部结构。"""
    result = {"role": "assistant", "content": msg.content or ""}
    if msg.tool_calls:
        result["tool_calls"] = [{"id": tc.id, "type": "function", "function": {
            "name": tc.function.name, "arguments": tc.function.arguments,
        }} for tc in msg.tool_calls]
    return result


async def run_case(mode, question, model_name, create, execute, schema) -> dict:
    """固定先查由应用预填真实工具结果；两组后续使用相同提示和工具预算。"""
    if mode not in {"fixed_first", "on_demand"}:
        raise ValueError("未知对照模式")
    messages = [{"role": "system", "content": SYSTEM_PROMPT},
                {"role": "user", "content": question}]
    events, requests, seen = [], [], set()
    calls, total_tokens = 0, 0

    def dispatch(name, arguments, call_id, origin):
        nonlocal calls
        signature = (name, json.dumps(arguments, sort_keys=True, ensure_ascii=False))
        if name != "search_docs":
            outcome = {"result": "[错误] 本实验只允许 search_docs", "raw_hits": []}
        elif signature in seen:
            outcome = {"result": "[错误] 相同参数已经执行，请依据已有结果或改写查询", "raw_hits": []}
        elif calls >= 4:
            outcome = {"result": "[错误] 已达 4 次只读检索预算，请依据现有证据回答", "raw_hits": []}
        else:
            seen.add(signature)
            calls += 1
            outcome = execute(arguments)
        events.append({"type": "tool", "id": call_id, "origin": origin,
                       "name": name, "arguments": arguments, **outcome})
        messages.append({"role": "tool", "tool_call_id": call_id, "content": outcome["result"]})

    if mode == "fixed_first":
        arguments = {"query": question, "top_k": 3}
        call_id = "application_prefetch"
        messages.append({"role": "assistant", "content": "", "tool_calls": [{
            "id": call_id, "type": "function", "function": {
                "name": "search_docs", "arguments": json.dumps(arguments, ensure_ascii=False),
            },
        }]})
        dispatch("search_docs", arguments, call_id, "application")

    answer, error = "", None
    for turn in range(4):
        final_turn = turn == 3 or total_tokens >= 12000
        request = {"model": model_name, "messages": deepcopy(messages),
                   "temperature": 0.3, "max_tokens": 1400}
        if not final_turn:
            request.update(tools=[schema], tool_choice="auto")
        requests.append(deepcopy(request))
        try:
            response = await create(**request)
        except Exception as exc:
            error = type(exc).__name__
            break
        usage = response.usage
        total_tokens += getattr(usage, "total_tokens", 0) if usage else 0
        msg = response.choices[0].message
        events.append({"type": "model", "turn": turn + 1, "message": assistant_message(msg),
                       "total_tokens": getattr(usage, "total_tokens", 0) if usage else 0,
                       "finish_reason": getattr(response.choices[0], "finish_reason", None)})
        messages.append(assistant_message(msg))
        if not msg.tool_calls:
            answer = msg.content or ""
            break
        for tc in msg.tool_calls:
            try:
                arguments = json.loads(tc.function.arguments)
            except (json.JSONDecodeError, TypeError):
                outcome = {"type": "tool", "id": tc.id, "origin": "model",
                           "name": tc.function.name, "arguments": None,
                           "result": "[错误] 非法 JSON 参数，未执行工具", "raw_hits": []}
                events.append(outcome)
                messages.append({"role": "tool", "tool_call_id": tc.id, "content": outcome["result"]})
                continue
            dispatch(tc.function.name, arguments, tc.id, "model")
        if final_turn:
            error = "model_requested_tools_on_final_turn"
            break
    return {"mode": mode, "answer": answer, "error": error, "events": events,
            "requests": requests, "messages": messages, "retrieval_attempts": calls,
            "model_calls": len(requests), "total_tokens": total_tokens}


async def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dataset", type=Path, required=True)
    parser.add_argument("--query-id", default="Q03")
    parser.add_argument("--baseline", type=Path, help="复用同快照、同查询的真实原始命中")
    parser.add_argument("--docker-container")
    parser.add_argument("--retrieval", choices=["vector", "hybrid"], default="vector")
    parser.add_argument("--output-dir", type=Path, required=True)
    args = parser.parse_args()
    if args.output_dir.exists():
        parser.error("输出目录已存在，请保留原始轨迹并选新目录")
    payload = args.dataset.read_bytes()
    dataset = json.loads(payload)
    manifest, documents, snapshot, model, chunks = prepare()
    validate_dataset(dataset, snapshot, chunks)
    if dataset["embedding"] != manifest["embedding"]:
        raise ValueError("模型配置与标签不一致")
    item = next((q for q in dataset["queries"] if q["id"] == args.query_id), None)
    if item is None:
        raise ValueError("查询 ID 不存在")
    # 受控循环的单元测试不需要真实工具包或 provider 初始化。
    from services.agent import doc_search
    from services.agent.registry import call_tool, tool_schemas

    cache = {}
    if args.baseline:
        baseline = json.loads(args.baseline.read_text())
        if baseline["snapshot_id"] != snapshot or baseline["top_k"] != 3:
            raise ValueError("基线快照或 top-k 不一致")
        if baseline["embedding"] != manifest["embedding"]:
            raise ValueError("基线模型配置不一致")
        if baseline.get("retrieval_mode", "vector") != args.retrieval:
            raise ValueError("基线检索模式不一致，请用相同 --retrieval")
        cache = {row["query"]: row["raw_hits"] for row in baseline["queries"]}

    def execute(arguments):
        raw_hits = []

        def adapter(query, top_k):
            if top_k != 3:
                raise ValueError("本次对照固定 top_k=3")
            if query not in cache:
                def vector_search(manifest, snapshot, model, chunks, query, top_k):
                    return (retrieve_via_docker(manifest, snapshot, model, chunks, query, args.docker_container, top_k)
                            if args.docker_container else retrieve(manifest, snapshot, model, chunks, query, top_k))
                if args.retrieval == "hybrid":
                    with patch("rag.store.retrieve", side_effect=vector_search):
                        cache[query] = retrieve_hybrid(manifest, snapshot, model, chunks, query, 3)
                else:
                    cache[query] = vector_search(manifest, snapshot, model, chunks, query, 3)
            raw_hits.extend(cache[query])
            return cache[query]

        with patch.object(doc_search, "retrieve_from_store", side_effect=adapter):
            result = call_tool("search_docs", arguments)
        return {"result": result, "raw_hits": raw_hits}

    schema = deepcopy(next(s for s in tool_schemas() if s["function"]["name"] == "search_docs"))
    schema["function"]["parameters"]["properties"]["top_k"].update(minimum=3, maximum=3, default=3)
    # 外部 API 配置沿用项目已有客户端，不打印或保存密钥。
    from services.llm.client import client, provider

    args.output_dir.mkdir(parents=True)
    report = {"dataset_id": dataset["dataset_id"], "dataset_sha256": hashlib.sha256(payload).hexdigest(),
              "retrieval_mode": args.retrieval,
              "snapshot_id": snapshot, "embedding": manifest["embedding"], "query_id": item["id"],
              "question": item["query"], "provider": provider.name, "model": provider.model,
              "created_at_utc": datetime.now(timezone.utc).isoformat(),
              "system_prompt": SYSTEM_PROMPT, "temperature": 0.3,
              "max_retrieval_attempts": 4, "max_model_calls_per_mode": 4, "cases": [],
              "scope": "独立只读受控循环，仅提供 search_docs；未修改或运行生产 agent_loop，不执行工单或其他写工具。",
              "limitations": "每组仅一次模型采样；先固定后按需；共享同查询的真实命中缓存；不能据此推断策略普遍优劣。"}
    try:
        for mode in ("fixed_first", "on_demand"):
            case = await run_case(mode, item["query"], provider.model,
                                  client.chat.completions.create, execute, schema)
            bodies = {}
            for event in case["events"]:
                if event["type"] == "tool":
                    for citation, body in visible_bodies(event["result"]).items():
                        if len(body) > len(bodies.get(citation, "")):
                            bodies[citation] = body
            citations = sorted(set(re.findall(r"[a-z][a-z0-9-]*#H\d+(?:\.p\d+)?", case["answer"])))
            case["cited_chunks"] = citations
            case["unprovided_citations"] = sorted(set(citations) - bodies.keys())
            case["visible_evidence_checks"] = evidence_checks(item["evidence_requirements"], bodies)
            case["citation_semantic_review"] = "pending_manual_review"
            report["cases"].append(case)
            (args.output_dir / f"{mode}.json").write_text(json.dumps(case, ensure_ascii=False, indent=2) + "\n")
            (args.output_dir / f"{mode}-answer.md").write_text(case["answer"] + "\n")
            (args.output_dir / "comparison.json").write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n")
            print(f"{mode}：模型调用 {case['model_calls']} 次，检索尝试 {case['retrieval_attempts']} 次，"
                  f"tokens={case['total_tokens']}，error={case['error']}", flush=True)
    finally:
        await client.close()
    return 1 if any(case["error"] for case in report["cases"]) else 0


if __name__ == "__main__":
    try:
        raise SystemExit(asyncio.run(main()))
    except Exception as error:
        detail = str(error) if isinstance(error, (ValueError, FileExistsError, ImportError)) else type(error).__name__
        print(f"[错误] {detail}", file=sys.stderr)
        raise SystemExit(1)
