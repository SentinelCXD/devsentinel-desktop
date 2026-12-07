"""小语料混合检索：用词项补精确线索，用名次融合避免混加不同分数。"""

from collections import Counter
import math
import re


def terms(text: str) -> list[str]:
    """保留配置键和函数名，中文用双字词项，避免引入在线分词依赖。"""
    result = re.findall(r"[a-z0-9_]+", text.lower())
    for run in re.findall(r"[\u4e00-\u9fff]+", text):
        result.extend(run[index:index + 2] for index in range(len(run) - 1))
        if len(run) == 1:
            result.append(run)
    return result


def bm25(query: str, documents: dict[str, str], limit: int) -> list[tuple[str, float]]:
    """按整库长度和文档频率计分，无词项交集时不伪造关键词命中。"""
    if not documents:
        return []
    counters = {key: Counter(terms(text)) for key, text in documents.items()}
    lengths = {key: sum(counts.values()) for key, counts in counters.items()}
    average = sum(lengths.values()) / len(lengths) or 1
    query_terms = set(terms(query))
    frequencies = {term: sum(term in counts for counts in counters.values()) for term in query_terms}
    scores = {}
    for key, counts in counters.items():
        score = 0.0
        for term in query_terms:
            tf = counts[term]
            if not tf:
                continue
            idf = math.log(1 + (len(counters) - frequencies[term] + 0.5) / (frequencies[term] + 0.5))
            score += idf * tf * 2.2 / (tf + 1.2 * (0.25 + 0.75 * lengths[key] / average))
        if score > 0:
            scores[key] = score
    return sorted(scores.items(), key=lambda item: (-item[1], item[0]))[:limit]


def rrf(rankings: list[list[str]], limit: int, constant: int = 60) -> list[tuple[str, float]]:
    """每路只计算一次 ID 贡献，缺席贡献为零，跨路累加。"""
    scores: dict[str, float] = {}
    for ranking in rankings:
        seen = set()
        for rank, citation in enumerate(ranking, 1):
            if citation in seen:
                continue
            seen.add(citation)
            scores[citation] = scores.get(citation, 0.0) + 1 / (constant + rank)
    return sorted(scores.items(), key=lambda item: (-item[1], item[0]))[:limit]
