"""固定开发集标签后再查看排名，分开记录 chunk Recall 与可见证据覆盖。"""

import argparse
from collections import Counter
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re
import subprocess
import sys
from unittest.mock import patch


BACKEND = Path(__file__).resolve().parents[1]
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from rag.metrics import recall_at_k
from rag.store import (
    QUERY_PREFIX, SPLITTER_VERSION, prepare, retrieve, retrieve_hybrid, token_count, vector_literal,
)


def validate_dataset(dataset: dict, snapshot: str, chunks: list) -> None:
    """拒绝快照和标注错位，避免用失效的 chunk ID 计算漂亮分数。"""
    if dataset.get("review_status") != "frozen_guided_development_v1":
        raise ValueError("需要固定版本的辅导标注开发集，不能直接运行待复核草案")
    if dataset.get("snapshot_id") != snapshot:
        raise ValueError("标签与当前语料快照不同，必须先重新复核标签")
    catalog = {chunk.doc_id + "#" + chunk.chunk_id: chunk.content for chunk in chunks}
    queries = dataset.get("queries", [])
    if not queries or len({item["id"] for item in queries}) != len(queries):
        raise ValueError("查询为空或查询 ID 重复")
    for item in queries:
        gold = item["gold_chunks"]
        if not item["query"].strip() or not gold or len(set(gold)) != len(gold):
            raise ValueError(f"{item['id']} 的查询或相关标签无效")
        if not set(gold) <= catalog.keys():
            raise ValueError(f"{item['id']} 包含不存在的 chunk")
        requirements = item.get("evidence_requirements", [])
        if not requirements:
            raise ValueError(f"{item['id']} 缺少证据要求")
        supported = set()
        for requirement in requirements:
            if not requirement["supports"]:
                raise ValueError(f"{item['id']} 的证据要求没有支持片段")
            for support in requirement["supports"]:
                citation, anchors = support["citation"], support["anchors"]
                if citation not in gold or not anchors:
                    raise ValueError(f"{item['id']} 的证据锚点没有对应到相关片段")
                if not all(anchor in catalog[citation] for anchor in anchors):
                    raise ValueError(f"{item['id']} / {citation} 的锚点与原文不符")
                supported.add(citation)
        if supported != set(gold):
            raise ValueError(f"{item['id']} 的部分相关片段未说明支持哪项要求")


def retrieve_via_docker(manifest, snapshot, model, chunks, query, container, top_k=3):
    """终端未导出密码时走容器本地认证；仍使用同快照的 pgvector 精确排序。"""
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*", container):
        raise ValueError("容器名格式无效")
    if type(top_k) is not int or not 1 <= top_k <= len(chunks):
        raise ValueError("候选数量超出当前语料范围")
    text = QUERY_PREFIX + query
    if token_count(model, text) > model.max_seq_length:
        raise ValueError("查询超出模型 token 上限")
    vector = model.encode([text], normalize_embeddings=True, show_progress_bar=False)[0]
    config = manifest["embedding"]
    # psql 对 :'name' 做 SQL 字面量引用；变量通过 argv 传入，不拼接 SQL 值。
    sql = """
BEGIN READ ONLY;
SET LOCAL statement_timeout = '10s';
WITH eligible AS (
    SELECT * FROM rag_lab_chunks
    WHERE snapshot_id = :'snapshot'
      AND model_name = :'model_name' AND model_revision = :'model_revision'
), hits AS (
    SELECT doc_id, chunk_id, source_path, kind, review_status, context, section,
           char_start, char_end, content, embedding <=> :'query_vector'::vector AS distance
    FROM eligible ORDER BY distance ASC, doc_id, chunk_id LIMIT :top_k
)
SELECT json_build_object(
    'chunk_count', (SELECT count(*) FROM eligible),
    'results', COALESCE((SELECT json_agg(hits ORDER BY distance, doc_id, chunk_id)
                         FROM hits), '[]'::json)
);
ROLLBACK;
"""
    command = ["docker", "exec", "-i", container, "psql", "-X", "-q", "-A", "-t",
               "-v", "ON_ERROR_STOP=1", "-U", "devsentinel", "-d", "devsentinel"]
    for key, value in {
        "snapshot": snapshot, "model_name": config["model"],
        "model_revision": config["revision"], "query_vector": vector_literal(vector), "top_k": str(top_k),
    }.items():
        command.extend(["-v", f"{key}={value}"])
    completed = subprocess.run(command, input=sql, text=True, capture_output=True, timeout=30)
    if completed.returncode:
        raise RuntimeError("容器只读查询失败，请核对容器状态、数据库及 vector 表")
    payload = json.loads(completed.stdout)
    if payload["chunk_count"] != len(chunks):
        raise ValueError("数据库当前模型与语料快照未完整入库")
    hits = payload["results"]
    for row in hits:
        row["citation"] = row["doc_id"] + "#" + row["chunk_id"]
        row["similarity"] = 1.0 - row["distance"]
    return hits


def visible_bodies(text: str) -> dict[str, str]:
    """只检查工具真正展示的正文，不能用出处或引言替代证据。"""
    result = {}
    for block in re.split(r"(?m)^Citation: ", text)[1:]:
        citation, _, rest = block.partition("\n")
        _, marker, content = rest.partition("\nContent: ")
        if marker:
            result[citation] = content.split("\nSimilarity: ", 1)[0]
    return result


def evidence_checks(requirements: list[dict], bodies: dict[str, str]) -> list[dict]:
    """用预先固定的原文锚点定位损失，不把相似度当证据完整性。"""
    return [{
        "id": requirement["id"], "description": requirement["description"],
        "covered_by": [support["citation"] for support in requirement["supports"]
                       if support["citation"] in bodies
                       and all(anchor in bodies[support["citation"]]
                               for anchor in support["anchors"])],
    } for requirement in requirements]


def evaluate_hits(item: dict, hits: list[dict]) -> dict:
    """原始排名只取前三；回放真实命中到现有工具，分开核对模型和 UI 文本。"""
    # 工具包入口会初始化项目 LLM 客户端；仅回放时加载，让标签校验无需 API 配置。
    from services.agent import doc_search

    ranking = [hit["citation"] for hit in hits]
    # 仅替换独立评测进程的检索适配器，真实数据库结果不再重复编码和查询。
    # 这验证现有 search_docs 的格式化与截断，不声称 Agent 实际调用了工具。
    with patch.object(doc_search, "retrieve_from_store", return_value=hits):
        tool_text = doc_search.search_docs(item["query"], top_k=3)
    if not tool_text.startswith("[检索结果]") and hits:
        raise ValueError("命中结果未能转换成有效工具输出")
    requirements = item["evidence_requirements"]
    checks = {
        "raw": evidence_checks(requirements, {hit["citation"]: hit["content"] for hit in hits}),
        "tool": evidence_checks(requirements, visible_bodies(tool_text)),
        "ui": evidence_checks(requirements, visible_bodies(tool_text[:2000])),
    }
    return {
        "id": item["id"], "query": item["query"], "gold_chunks": item["gold_chunks"],
        "ranking": ranking, "recall_at_1": recall_at_k(ranking, item["gold_chunks"], 1),
        "recall_at_3": recall_at_k(ranking, item["gold_chunks"], 3),
        "recall_at_3_ceiling": min(3, len(item["gold_chunks"])) / len(item["gold_chunks"]),
        "missing_gold_at_3": sorted(set(item["gold_chunks"]) - set(ranking)),
        "evidence_checks": checks,
        "all_evidence_covered": {stage: all(check["covered_by"] for check in values)
                                 for stage, values in checks.items()},
        "raw_hits": hits, "tool_text": tool_text, "ui_text": tool_text[:2000],
        "body_truncated_chunks": [citation for citation, body in visible_bodies(tool_text).items()
                                  if "正文被截断" in body],
        "omitted_tool_chunks": sorted(set(ranking) - visible_bodies(tool_text).keys()),
    }


def write_report(report: dict, directory: Path) -> None:
    """新建运行目录保留原始结果，避免覆盖后只剩调优后的成功轨迹。"""
    directory.mkdir(parents=True, exist_ok=False)
    (directory / "results.json").write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n")
    rows = report["queries"]
    lines = [f"# RAG 检索评测 · {report['retrieval_mode']}", "",
             "六条已读语料上的辅导标注查询；含 AI 修正，不是独立人工标注或未见测试集。", "",
             f"数据集：`{report['dataset_id']}`；标签 SHA-256：`{report['dataset_sha256']}`。", "",
             f"语料：{report['document_count']} 篇、{report['chunk_count']} 块；transport：`{report['transport']}`。", "",
             "| 查询 | 相关数 | Recall@1 | Recall@3 | 原始锚点齐全 | 工具锚点齐全 | UI 锚点齐全 |",
             "|---|---:|---:|---:|---|---|---|"]
    for row in rows:
        complete = row["all_evidence_covered"]
        flags = ["是" if complete[stage] else "否" for stage in ("raw", "tool", "ui")]
        lines.append(f"| {row['id']} | {len(row['gold_chunks'])} | {row['recall_at_1']:.4f} | "
                     f"{row['recall_at_3']:.4f} | {' | '.join(flags)} |")
    lines += ["", f"宏平均 Recall@1：**{report['macro_recall_at_1']:.4f}**；"
              f"Recall@3：**{report['macro_recall_at_3']:.4f}**。", "",
              "部分查询有 4 个相关片段，Recall@3 上限为 0.75。重复证据未找齐不等于回答所需证据不齐。", "",
              "锚点齐全表示预先指定的原文可见，不等于模型理解或引用正确。锚点缺失也不代表完全没有可用证据：例如展示的原始日志行可能足以支持字段缺失判断。工具文本由真实命中回放至现有 search_docs，未调用生成模型；UI 文本按当前循环的 2000 字符事件规则另行检查。", ""]
    for row in rows:
        lines += [f"## {row['id']}", "", row["query"], "",
                  "排名：" + " → ".join(row["ranking"]), "",
                  "未召回的相关片段：" + ("、".join(row["missing_gold_at_3"]) or "无"), ""]
        for stage in ("raw", "tool", "ui"):
            missing = [check["id"] for check in row["evidence_checks"][stage] if not check["covered_by"]]
            lines.append(f"- {stage} 缺少的证据要求：" + ("、".join(missing) or "无"))
        lines.append("")
        (directory / f"{row['id']}-tool.txt").write_text(row["tool_text"] + "\n")
    (directory / "report.md").write_text("\n".join(lines))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dataset", type=Path, required=True)
    parser.add_argument("--output-dir", type=Path)
    parser.add_argument("--docker-container", help="显式选择容器内 psql 的只读连接方式")
    parser.add_argument("--retrieval", choices=["vector", "hybrid"], default="hybrid")
    parser.add_argument("--validate-only", action="store_true", help="只核对标签、锚点与离线语料，不查看排名")
    args = parser.parse_args()
    if not args.validate_only and not args.output_dir:
        parser.error("运行检索需要新的 --output-dir")
    if args.output_dir and args.output_dir.exists():
        parser.error("输出目录已存在，请保留旧结果并选择新目录")
    payload = args.dataset.read_bytes()
    dataset = json.loads(payload)
    manifest, documents, snapshot, model, chunks = prepare()
    validate_dataset(dataset, snapshot, chunks)
    if dataset["embedding"] != manifest["embedding"]:
        raise ValueError("标签的模型配置与当前 manifest 不一致")
    if args.validate_only:
        print(f"标签、锚点、模型和快照检查通过：{len(dataset['queries'])} 条查询、{len(chunks)} 块；未运行检索")
        return 0
    rows = []
    for item in dataset["queries"]:
        def vector_search(manifest, snapshot, model, chunks, query, top_k):
            return (retrieve_via_docker(manifest, snapshot, model, chunks, query, args.docker_container, top_k)
                    if args.docker_container else retrieve(manifest, snapshot, model, chunks, query, top_k))
        if args.retrieval == "hybrid":
            with patch("rag.store.retrieve", side_effect=vector_search):
                hits = retrieve_hybrid(manifest, snapshot, model, chunks, item["query"], 3)
        else:
            hits = vector_search(manifest, snapshot, model, chunks, item["query"], 3)
        rows.append(evaluate_hits(item, hits))
        print(f"{item['id']} 完成：Recall@1={rows[-1]['recall_at_1']:.4f}，Recall@3={rows[-1]['recall_at_3']:.4f}")
    report = {
        "created_at_utc": datetime.now(timezone.utc).isoformat(),
        "retrieval_mode": args.retrieval,
        "dataset_id": dataset["dataset_id"], "dataset_sha256": hashlib.sha256(payload).hexdigest(),
        "dataset_review_status": dataset["review_status"], "limitations": dataset["review_limitations"],
        "snapshot_id": snapshot, "embedding": manifest["embedding"], "splitter": SPLITTER_VERSION,
        "query_prefix": QUERY_PREFIX, "normalized": True, "top_k": 3,
        "document_count": len(documents), "chunk_count": len(chunks),
        "chunks_by_kind": dict(Counter(chunk.kind for chunk in chunks)),
        "transport": "docker_psql_read_only" if args.docker_container else "psycopg",
        "generation_model_called": False,
        "tool_output_mode": "actual_db_hits_replayed_through_search_docs",
        "macro_recall_at_1": sum(row["recall_at_1"] for row in rows) / len(rows),
        "macro_recall_at_3": sum(row["recall_at_3"] for row in rows) / len(rows),
        "queries": rows,
    }
    write_report(report, args.output_dir)
    (args.output_dir / "dataset.json").write_bytes(payload)
    print(f"已保存结果：{args.output_dir / 'report.md'}")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as error:
        # 不输出 subprocess argv、数据库连接信息或未知异常的敏感详情。
        detail = str(error) if isinstance(error, (ValueError, FileExistsError, ImportError)) else type(error).__name__
        print(f"[错误] {detail}", file=sys.stderr)
        raise SystemExit(1)
