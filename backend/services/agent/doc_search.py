"""检索故障参考资料，保留片段出处、资料状态与证据边界。"""

from .tools import _truncate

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
            parts = []
            for hit in hits:
                parts.append(format_hit(hit))
            body = "\n\n".join(parts)
            text = (
                f"[检索结果] 返回 {len(hits)} 个候选片段，"
                "不代表当前故障已得到证实。\n\n"
                f"{body}"
            )

    except ValueError as exc:
        # 保留校验原因，便于区分缺少配置与快照不完整。
        text = f"[错误] 文档检索失败：ValueError：{exc}"
    except Exception as exc:
        text = f"[错误] 文档检索失败：{type(exc).__name__}"

    return _truncate(text.splitlines(), max_lines=80)


def retrieve_from_store(query: str, top_k: int) -> list[dict]:
    """复用已有入库实验，查询当前语料快照。"""
    from rag.store import prepare, retrieve

    manifest, _documents, snapshot, model, chunks = prepare()

    return retrieve(
        manifest=manifest,
        snapshot=snapshot,
        model=model,
        chunks=chunks,
        query=query,
        top_k=top_k,
    )


def format_hit(hit: dict, body_limit: int = BODY_CHAR_LIMIT) -> str:
    """为片段尾部的证据边界留出空间，超限仍显式标记并受总输出限制。"""
    # 读取 content，仅限制正文长度，超过上限时添加截断提示。
    content = hit.get("content", "")
    if len(content) > body_limit:
        content = content[:body_limit] + "...（正文被截断）"

    # 保留 citation、source_path、section、kind、review_status、context。
    citation = hit.get("citation", "")
    source_path = hit.get("source_path", "")
    section = hit.get("section", "")
    kind = hit.get("kind", "")
    review_status = hit.get("review_status", "")
    context = hit.get("context", "")

    # 展示 similarity，最终返回格式化字符串。
    similarity = hit.get("similarity", 0)
    return (
        f"Citation: {citation}\n"
        f"Source Path: {source_path}\n"
        f"Section: {section}\n"
        f"Kind: {kind}\n"
        f"Review Status: {review_status}\n"
        f"Context: {context}\n"
        f"Content: {content}\n"
        f"Similarity: {similarity:.4f}"
    )
