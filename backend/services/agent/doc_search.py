"""检索故障参考资料，保留片段出处、资料状态与证据边界。"""

import os
import re

from .tools import _truncate
from .context import excerpt

BODY_CHAR_LIMIT = 900


def search_docs(query: str, top_k: int = 3) -> str:
    """把检索结果或失败原因转成模型可读取的 observation。"""
    try:
        if not isinstance(query, str) or not query.strip():
            raise ValueError("query 必须是非空字符串")

        if type(top_k) is not int or not 1 <= top_k <= 5:
            raise ValueError("top_k 必须是 1 至 5 的整数")

        query = query.strip()
        hits = retrieve_from_store(query, top_k)

        if not hits:
            text = "[未命中] 本次检索未返回候选片段"
        else:
            header = (
                f"[检索结果] 返回 {len(hits)} 个候选片段，"
                "不代表当前故障已得到证实。正文节选或分片缺失时可按 doc#chunk 补查。\n\n"
            )
            parts = [format_hit(hit, query=query) for hit in hits]
            text = header + "\n\n".join(parts)
            if len(text) > 4000 or len(text.splitlines()) > 80:
                # 每个候选分配完整块预算，避免第一块挤掉后续出处及适用范围。
                chars = (4000 - len(header) - 2 * (len(hits) - 1)) // len(hits)
                lines = (80 - len(header.splitlines()) - 2 * (len(hits) - 1)) // len(hits)
                parts = [format_hit(hit, block_limit=chars, block_lines=lines, query=query) for hit in hits]
                text = header + "\n\n".join(parts)

    except ValueError as exc:
        # 保留校验原因，便于区分缺少配置与快照不完整。
        text = f"[错误] 文档检索失败：ValueError：{exc}"
    except Exception as exc:
        text = f"[错误] 文档检索失败：{type(exc).__name__}"

    return _truncate(text.splitlines(), max_lines=80)


def retrieve_from_store(query: str, top_k: int) -> list[dict]:
    """复用已有入库实验，查询当前语料快照。"""
    from rag.store import prepare, retrieve, retrieve_hybrid

    mode = os.getenv("DEVSENTINEL_RAG_RETRIEVAL", "hybrid")
    if mode not in {"hybrid", "vector"}:
        raise ValueError("DEVSENTINEL_RAG_RETRIEVAL 仅支持 hybrid 或 vector")
    manifest, _documents, snapshot, model, chunks = prepare()
    # 显式 ID 补查在两种模式下都可用；vector 作为候选排序回退选项。
    exact = bool(re.search(r"[a-z][a-z0-9-]*#H\d+", query))
    search = retrieve_hybrid if mode == "hybrid" or exact else retrieve
    return search(
        manifest=manifest,
        snapshot=snapshot,
        model=model,
        chunks=chunks,
        query=query,
        top_k=top_k,
    )


def format_hit(hit: dict, body_limit: int = BODY_CHAR_LIMIT, *, block_limit: int = 4000,
               block_lines: int = 80, query: str = "") -> str:
    """为片段尾部的证据边界留出空间，超限仍显式标记并受总输出限制。"""
    # 元数据单独有界，不能用巨大引言挤掉正文或其余候选。
    citation = hit.get("citation", "")
    source_path = hit.get("source_path", "")
    section = hit.get("section", "")
    kind = hit.get("kind", "")
    review_status = hit.get("review_status", "")
    context = " ".join(hit.get("context", "").splitlines())
    if len(context) > 300:
        context = context[:270] + "... [已截断元数据]"

    # 展示 similarity，最终返回格式化字符串。
    similarity = hit.get("similarity")
    score = f"{similarity:.4f}" if similarity is not None else "未计算（关键词或精确 ID 命中）"
    related = hit.get("related_citations", [])
    related_line = f"Related: {', '.join(related[:4])}（仅名称，需补查正文）\n" if related else ""
    prefix = (
        f"Citation: {citation}\n"
        f"Source Path: {source_path}\n"
        f"Section: {section}\n"
        f"Kind: {kind}\n"
        f"Review Status: {review_status}\n"
        f"Context: {context}\n"
        f"{related_line}Content: "
    )
    suffix = f"\nSimilarity: {score}"
    available = max(0, min(body_limit, block_limit - len(prefix) - len(suffix)))
    content = excerpt(hit.get("content", ""), available,
                      max(1, block_lines - len(prefix.splitlines()) - 1), query)
    return prefix + content + suffix
