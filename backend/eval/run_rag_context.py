"""运行真实手写循环的诊断回归，保存请求、完整 observation 和引用可见性。

默认运行五个既有故障场景；--dataset 可运行固定 RAG 查询。评测消费者拒绝所有
审批请求，仍使用真实审批机制，不写工单。--docker-container 仅替换数据库传输，
保留生产查询编码、混合排序、工具格式化、消息压缩和真实模型调用。
"""

import argparse
import asyncio
from copy import deepcopy
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re
import sys
import time
from types import SimpleNamespace
from unittest.mock import patch

BACKEND = Path(__file__).resolve().parents[1]
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from rag.eval_recall import retrieve_via_docker, visible_bodies
from rag.store import read_corpus
from services.agent import loop, registry
from services.llm.client import client, provider


def field(path: Path, name: str) -> str:
    for line in path.read_text().splitlines():
        if line.startswith(name + ":"):
            return line.split(":", 1)[1].strip().strip('"')
    return ""


def report_text(report: dict) -> str:
    lines = ["# 上下文工程与 RAG · 真实 Agent 回归", "", report["scope"], "",
             "判定中的 commit 命中是旧基线沿用的启发式；引用可见不等于内容支持，仍需语义复核。", "",
             "| 用例 | commit 命中 | 模型请求 | 工具调用 | 检索次数 | 未提供引用 | 压缩请求 | 错误 |",
             "|---|---|---:|---:|---:|---|---:|---|"]
    for case in report["cases"]:
        lines.append(f"| {case['id']} | {case['commit_hit']} | {len(case['requests'])} | "
                     f"{len(case['tool_trace'])} | {sum(t['name'] == 'search_docs' for t in case['tool_trace'])} | "
                     f"{', '.join(case['unprovided_citations']) or '无'} | "
                     f"{sum(v['original_bytes'] > v['sent_bytes'] for v in case['context_views'])} | {case['error'] or '无'} |")
    lines += ["", "仅一次模型采样；本地工具通道，无外部 MCP 会话。审批均拒绝并回填，未验证工单创建。",
              "场景标准根因与历史请求归因不同；答案需保留实际运行证据不足的限制。", ""]
    return "\n".join(lines)


async def run_one(case: dict, output: Path, timeout: float) -> dict:
    requests, responses, tool_trace, events, context_views = [], [], [], [], []
    started = time.monotonic()
    real_context = loop.build_context

    async def create(**kwargs):
        requests.append(deepcopy(kwargs))
        print(f"  {case['id']}: model round {len(requests)}", flush=True)
        response = await client.chat.completions.create(**kwargs)
        responses.append({"total_tokens": response.usage.total_tokens if response.usage else 0,
                          "finish_reason": response.choices[0].finish_reason})
        return response

    def dispatch(name, arguments):
        result = registry.call_tool(name, arguments)
        tool_trace.append({"name": name, "arguments": arguments, "result": result})
        return result

    def context(*args, **kwargs):
        view = real_context(*args, **kwargs)
        context_views.append({"original_bytes": view.original_bytes, "sent_bytes": view.sent_bytes})
        return view

    async def collect():
        async for event in loop.agent_loop(case["question"]):
            events.append(event)
            if event["type"] == "approval_required":
                loop.resolve_approval(event["approval_id"], False)

    error = None
    with patch.object(loop, "client", SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))), \
            patch.object(loop, "call_tool", side_effect=dispatch), patch.object(loop, "build_context", side_effect=context):
        try:
            await asyncio.wait_for(collect(), timeout)
        except Exception as exc:
            error = type(exc).__name__
    answer = "".join(event.get("text", "") for event in events if event["type"] == "content")
    visible = {}
    for request in requests:
        for message in request["messages"]:
            if message["role"] == "tool":
                visible.update(visible_bodies(message["content"]))
    citations = sorted(set(re.findall(r"[a-z][a-z0-9-]*#H\d+(?:\.p\d+)?", answer)))
    expected = case.get("expected_commit")
    loop_errors = [event for event in events if event["type"] == "error"]
    error = error or (loop_errors[0].get("code", "agent_error") if loop_errors else None)
    result = {**case, "answer": answer, "requests": requests, "responses": responses,
              "events": events, "tool_trace": tool_trace, "context_views": context_views,
              "cited_chunks": citations, "unprovided_citations": sorted(set(citations) - visible.keys()),
              "commit_hit": expected in answer if expected else None,
              "seconds": round(time.monotonic() - started, 2), "error": error,
              "loop_errors": loop_errors,
              "total_tokens": sum(response["total_tokens"] for response in responses),
              "citation_semantic_review": "pending_manual_review"}
    (output / (case["id"] + ".json")).write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n")
    (output / (case["id"] + ".answer.md")).write_text(answer + "\n")
    return result


async def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-dir", required=True, type=Path)
    parser.add_argument("--docker-container")
    parser.add_argument("--dataset", type=Path)
    parser.add_argument("--scenario", help="只运行指定场景 ID 或查询 ID")
    parser.add_argument("--timeout", type=float, default=240)
    parser.add_argument("--context-bytes", type=int, help="只在本轮评测覆盖请求字节预算，以验证压缩路径")
    args = parser.parse_args()
    if args.output_dir.exists():
        parser.error("输出目录已存在，请保留旧结果")
    if args.dataset:
        payload = args.dataset.read_bytes()
        dataset = json.loads(payload)
        cases = [{"id": item["id"], "question": item["query"]} for item in dataset["queries"]]
        source = {"dataset_id": dataset["dataset_id"], "sha256": hashlib.sha256(payload).hexdigest()}
    else:
        cases = [{"id": path.stem, "question": field(path, "symptom"),
                  "expected_commit": field(path, "fault_commit").split()[0]}
                 for path in sorted((BACKEND / "fault_lab/scenarios").glob("*.yaml"))]
        source = {"scenarios": "fault_lab/scenarios", "query_mode": "unchanged_symptom"}
    if args.scenario:
        cases = [case for case in cases if case["id"] == args.scenario]
    if not cases:
        parser.error("没有匹配用例")
    args.output_dir.mkdir(parents=True)
    manifest, _documents, snapshot = read_corpus()
    report = {"created_at_utc": datetime.now(timezone.utc).isoformat(), "source": source,
              "corpus_snapshot": snapshot, "embedding": manifest["embedding"],
              "provider": provider.name, "model": provider.model, "cases": [],
              "scope": "真实 agent_loop、注册工具和模型；审批消费者全部拒绝；未更改生产权限或审批逻辑。",
              "db_transport": "docker_read_only" if args.docker_container else "psycopg"}
    report["context_byte_budget"] = args.context_bytes or loop.CONTEXT_MAX_BYTES
    if args.context_bytes is not None:
        if args.context_bytes <= 0:
            parser.error("context-bytes 必须为正")
    from contextlib import nullcontext
    def vector_search(manifest, snapshot, model, chunks, query, top_k):
        return retrieve_via_docker(manifest, snapshot, model, chunks, query, args.docker_container, top_k)
    transport = patch("rag.store.retrieve", side_effect=vector_search) if args.docker_container else nullcontext()
    try:
        with transport, patch.object(loop, "CONTEXT_MAX_BYTES", args.context_bytes or loop.CONTEXT_MAX_BYTES):
            for case in cases:
                result = await run_one(case, args.output_dir, args.timeout)
                report["cases"].append(result)
                (args.output_dir / "summary.json").write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n")
                (args.output_dir / "report.md").write_text(report_text(report))
                print(f"{case['id']}: commit_hit={result['commit_hit']}, error={result['error']}, tokens={result['total_tokens']}", flush=True)
    finally:
        await client.close()
    return int(any(case["error"] or case["loop_errors"] for case in report["cases"]))


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
