"""复用练习中验证的计数口径，让评测脚本独立于个人练习文件。"""


def recall_at_k(retrieved: list[str], gold: list[str], k: int) -> float:
    """先固定排名窗口再按唯一 ID 计数，避免重复命中抬高召回。"""
    if k <= 0 or not gold:
        raise ValueError("k 必须为正整数，且 gold 不能为空")
    gold_set = set(gold)
    top_k_retrieved = retrieved[:k]
    retrieved_set = set(top_k_retrieved)
    hits = retrieved_set.intersection(gold_set)
    return len(hits) / len(gold_set)
