"""共享语料准备与检索，确保 Agent 和离线评测使用同一快照和排序实现。

在 backend/ 下运行；preview 不连接数据库，其余命令使用本地 Postgres。
模型只从已有缓存加载，数据库密码从 DEVSENTINEL_DB_PASSWORD 读取。
"""

import argparse
from dataclasses import asdict, dataclass
import hashlib
import json
import os
from pathlib import Path
import re
import sys
from threading import RLock

if __package__ in {None, ""}:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from rag.ranking import bm25, rrf


ROOT = Path(__file__).resolve().parent
DIMENSIONS = 512
QUERY_PREFIX = "为这个句子生成表示以用于检索相关文章："
SPLITTER_VERSION = "h2-paragraph-v1"
_PREPARE_LOCK = RLock()
_MODEL_CACHE: dict[tuple, object] = {}
_PREPARED: tuple | None = None
VERIFY_QUERY = (
    "订单获取连接超时和503与POOL_MAX从10改为1有什么关系？"
    "结合日志和提交日期，还缺什么证据才能确认部署因果？"
)


@dataclass(frozen=True)
class Chunk:
    doc_id: str
    chunk_id: str
    source_path: str
    kind: str
    review_status: str
    context: str
    section: str
    char_start: int
    char_end: int
    content: str

    @property
    def embedding_text(self) -> str:
        """重复文档引言，避免合成标签和文档主题在后续小节中丢失。"""
        return self.context + "\n\n" + self.content


def read_corpus(root: Path = ROOT) -> tuple[dict, list[tuple[dict, str]], str]:
    manifest = json.loads((root / "manifest.json").read_text(encoding="utf-8"))
    documents = [
        (item, (root / item["file"]).read_text(encoding="utf-8"))
        for item in manifest["documents"]
    ]
    if not documents or len({item["id"] for item, _ in documents}) != len(documents):
        raise ValueError("manifest 的文档列表为空或文档 ID 重复")
    payload = {
        "manifest": manifest,
        "documents": documents,
        "splitter": SPLITTER_VERSION,
        "dimensions": DIMENSIONS,
        "query_prefix": QUERY_PREFIX,
        "normalized": True,
        "document_prefix": "preamble-including-title-v1",
    }
    snapshot = hashlib.sha256(
        json.dumps(payload, ensure_ascii=False, sort_keys=True).encode("utf-8")
    ).hexdigest()
    return manifest, documents, snapshot


def split_document(item: dict, text: str, status: str, fits) -> list[Chunk]:
    """优先保留标题小节；超长时仅在段落边界拆分，绝不静默截断证据。"""
    headings = list(re.finditer(r"^## (.+)$", text, re.MULTILINE))
    if not headings:
        raise ValueError(f"{item['id']} 没有二级标题，请先整理文档结构")
    context = text[:headings[0].start()].strip()
    chunks = []
    for index, heading in enumerate(headings):
        section_end = headings[index + 1].start() if index + 1 < len(headings) else len(text)
        section_start = heading.start()
        boundaries = [
            section_start + match.end()
            for match in re.finditer(r"\n[ \t]*\n", text[section_start:section_end])
        ]
        boundaries = sorted(set(boundaries + [section_end]))
        spans = []
        start = section_start
        while start < section_end:
            best_end = start
            for end in boundaries:
                if end <= start:
                    continue
                if fits(context + "\n\n" + text[start:end]):
                    best_end = end
                else:
                    break
            if best_end == start:
                raise ValueError(
                    f"{item['id']} / {heading.group(1)} 在字符 {start} 处的单段超长；"
                    "请先按句子或语义整理该段，尚未写入数据库"
                )
            spans.append((start, best_end))
            start = best_end
        for part, (start, end) in enumerate(spans, 1):
            chunk_id = f"H{index + 1}" + (f".p{part}" if len(spans) > 1 else "")
            chunks.append(Chunk(
                doc_id=item["id"], chunk_id=chunk_id, source_path=item["file"],
                kind=item["kind"], review_status=status, context=context,
                section=heading.group(1), char_start=start, char_end=end,
                content=text[start:end],
            ))
    return chunks


def load_model(manifest: dict):
    from sentence_transformers import SentenceTransformer
    import torch

    torch.set_num_threads(2)
    config = manifest["embedding"]
    if not re.fullmatch(r"[0-9a-f]{40}", config.get("revision", "")):
        raise ValueError("manifest 需要记录固定的 embedding revision")
    model = SentenceTransformer(
        config["model"], revision=config["revision"], device="cpu",
        cache_folder=str(ROOT / ".venv" / "model-cache"),
        trust_remote_code=False, local_files_only=True,
    )
    if model.get_embedding_dimension() != DIMENSIONS:
        raise ValueError("模型输出维度与本实验 vector(512) 表不一致")
    return model


def token_count(model, text: str) -> int:
    return len(model.tokenizer(text, truncation=False, verbose=False)["input_ids"])


def prepare() -> tuple:
    """按内容快照失效分块缓存，模型按版本复用，避免每次查询重复加载。"""
    global _PREPARED
    manifest, documents, snapshot = read_corpus()
    with _PREPARE_LOCK:
        if _PREPARED is not None and _PREPARED[2] == snapshot:
            return _PREPARED
        config = manifest["embedding"]
        key = (str(ROOT), config["model"], config["revision"])
        if key not in _MODEL_CACHE:
            # 只留当前模型，避免配置反复变化导致进程内模型无限积累。
            model = load_model(manifest)
            _MODEL_CACHE.clear()
            _MODEL_CACHE[key] = model
        model = _MODEL_CACHE[key]
        fits = lambda text: token_count(model, text) <= model.max_seq_length
        chunks = [chunk for item, text in documents
                  for chunk in split_document(item, text, manifest["status"], fits)]
        _PREPARED = (manifest, documents, snapshot, model, chunks)
        return _PREPARED


def vector_literal(vector) -> str:
    """用参数传递向量文本，避免额外引入适配库及字符串拼接 SQL。"""
    import numpy as np

    if vector.shape != (DIMENSIONS,) or not np.isfinite(vector).all():
        raise ValueError("向量维度错误或包含非有限数值")
    norm = float(np.linalg.norm(vector))
    if abs(norm - 1.0) > 1e-4:
        raise ValueError("本实验要求 L2 归一化后的非零向量")
    return "[" + ",".join(str(float(value)) for value in vector) + "]"


def connect():
    import psycopg

    password = os.environ.get("DEVSENTINEL_DB_PASSWORD")
    if not password:
        raise ValueError("当前终端未设置 DEVSENTINEL_DB_PASSWORD")
    return psycopg.connect(
        host="127.0.0.1", port=5433, dbname="devsentinel", user="devsentinel",
        password=password, connect_timeout=5,
    )


CREATE_TABLE = """
CREATE TABLE IF NOT EXISTS rag_lab_chunks (
    snapshot_id text NOT NULL,
    doc_id text NOT NULL,
    chunk_id text NOT NULL,
    source_path text NOT NULL,
    kind text NOT NULL,
    review_status text NOT NULL,
    context text NOT NULL,
    section text NOT NULL,
    char_start integer NOT NULL CHECK (char_start >= 0),
    char_end integer NOT NULL CHECK (char_end > char_start),
    content text NOT NULL,
    model_name text NOT NULL,
    model_revision text NOT NULL,
    embedding vector(512) NOT NULL,
    PRIMARY KEY (snapshot_id, doc_id, chunk_id)
)
"""


def ingest(manifest, snapshot, model, chunks) -> dict:
    texts = [chunk.embedding_text for chunk in chunks]
    vectors = model.encode(texts, normalize_embeddings=True, show_progress_bar=False)
    config = manifest["embedding"]
    rows = [
        (snapshot, *asdict(chunk).values(), config["model"], config["revision"], vector_literal(vector))
        for chunk, vector in zip(chunks, vectors, strict=True)
    ]
    # 编码和校验全部完成后才开启事务；失败时整批回滚，不留下半批数据。
    with connect() as connection:
        with connection.cursor() as cursor:
            cursor.execute(CREATE_TABLE)
            cursor.executemany("""
                INSERT INTO rag_lab_chunks (
                    snapshot_id, doc_id, chunk_id, source_path, kind, review_status,
                    context, section, char_start, char_end, content,
                    model_name, model_revision, embedding
                ) VALUES (
                    %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s::vector
                ) ON CONFLICT (snapshot_id, doc_id, chunk_id) DO NOTHING
            """, rows)
            cursor.execute(
                "SELECT count(*) FROM rag_lab_chunks WHERE snapshot_id = %s", (snapshot,)
            )
            count = cursor.fetchone()[0]
            if count != len(chunks):
                raise ValueError("数据库当前快照块数不符，请检查已有实验表")
    return {"snapshot_id": snapshot, "chunks_in_snapshot": count, "vector_shape": list(vectors.shape)}


def retrieve(manifest, snapshot, model, chunks, query: str, top_k: int) -> list[dict]:
    from psycopg.rows import dict_row

    text = QUERY_PREFIX + query
    if token_count(model, text) > model.max_seq_length:
        raise ValueError("查询超出模型 token 上限，请缩短查询")
    vector = model.encode([text], normalize_embeddings=True, show_progress_bar=False)[0]
    literal = vector_literal(vector)
    config = manifest["embedding"]
    with connect() as connection:
        with connection.cursor(row_factory=dict_row) as cursor:
            cursor.execute("""
                SELECT count(*) AS count FROM rag_lab_chunks
                WHERE snapshot_id = %s AND model_name = %s AND model_revision = %s
            """, (snapshot, config["model"], config["revision"]))
            if cursor.fetchone()["count"] != len(chunks):
                raise ValueError("当前语料/模型快照尚未完整入库，请先运行 ingest")
            cursor.execute("""
                SELECT doc_id, chunk_id, source_path, kind, review_status,
                       context, section, char_start, char_end, content,
                       embedding <=> %s::vector AS distance
                FROM rag_lab_chunks
                WHERE snapshot_id = %s AND model_name = %s AND model_revision = %s
                ORDER BY distance ASC, doc_id, chunk_id
                LIMIT %s
            """, (literal, snapshot, config["model"], config["revision"], top_k))
            results = cursor.fetchall()
    for row in results:
        row["citation"] = row["doc_id"] + "#" + row["chunk_id"]
        row["similarity"] = 1.0 - row["distance"]
    return results


def retrieve_hybrid(manifest: dict, snapshot: str, model, chunks: list[Chunk], query: str, top_k: int) -> list[dict]:
    """融合语义与精确线索；显式块 ID 支持针对缺口补查，不修改语料或标签。"""
    if not query.strip() or not 1 <= top_k <= 5:
        raise ValueError("需要非空查询及 1–5 的 top_k")
    catalog = {chunk.doc_id + "#" + chunk.chunk_id: chunk for chunk in chunks}
    requested = list(dict.fromkeys(re.findall(r"[a-z][a-z0-9-]*#H\d+(?:\.p\d+)?", query)))
    if requested:
        hits = [{**asdict(catalog[citation]), "citation": citation, "similarity": None,
                 "retrieval_method": "exact_citation"}
                for citation in requested if citation in catalog][:top_k]
    else:
        pool = min(len(chunks), max(12, top_k * 4))
        if pool == 0:
            return []
        vectors = retrieve(manifest, snapshot, model, chunks, query, pool)
        lexical = bm25(query, {citation: chunk.embedding_text for citation, chunk in catalog.items()}, pool)
        vector_ids = [hit["citation"] for hit in vectors]
        keyword_ids = [citation for citation, _ in lexical]
        by_id = {hit["citation"]: hit for hit in vectors}
        hits = []
        for citation, score in rrf([vector_ids, keyword_ids], top_k):
            hit = dict(by_id.get(citation, {**asdict(catalog[citation]),
                                          "citation": citation, "similarity": None}))
            hit.update(retrieval_method="bm25_rrf", rrf_score=score,
                       vector_rank=vector_ids.index(citation) + 1 if citation in vector_ids else None,
                       keyword_rank=keyword_ids.index(citation) + 1 if citation in keyword_ids else None)
            hits.append(hit)
    for hit in hits:
        # 提供同小节分片的名称，模型可按 ID 补查；名称不冒充已提供正文。
        root = hit["chunk_id"].split(".p")[0]
        hit["related_citations"] = [citation for citation, chunk in catalog.items()
                                    if chunk.doc_id == hit["doc_id"]
                                    and chunk.chunk_id.split(".p")[0] == root
                                    and citation != hit["citation"]]
        hit["snapshot_id"] = snapshot
    return hits


def check_evidence(documents, hits: list[dict]) -> list[dict]:
    """按原文区间检查两个不同段落，避免仅凭相似度宣布跨段证据已召回。"""
    source = next(text for item, text in documents if item["id"] == "pool-exhausted")
    anchors = [
        ("参数变化与超时到503的机制", "提交 `783f100`", "提交说明只有"),
        ("日志/提交日期与部署映射缺失", "专用日志为 11/08", "不要混入"),
    ]
    checks = []
    for label, begin, after in anchors:
        start = source.index(begin)
        end = source.index(after, start)
        covered = [
            row["citation"] for row in hits
            if row["doc_id"] == "pool-exhausted"
            and row["char_start"] <= start and row["char_end"] >= end
        ]
        checks.append({"evidence": label, "source_range": [start, end], "covered_by": covered})
    return checks


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=["preview", "ingest", "search", "verify"])
    parser.add_argument("--query", help="search 命令的检索查询")
    parser.add_argument("--top-k", type=int, default=3)
    parser.add_argument("--output", type=Path, help="将本次 JSON 结果另存为文件")
    args = parser.parse_args()
    if args.top_k < 1:
        parser.error("--top-k 必须大于零")
    if args.command == "search" and not (args.query and args.query.strip()):
        parser.error("search 需要非空 --query")
    manifest, documents, snapshot, model, chunks = prepare()
    report = {
        "command": args.command, "snapshot_id": snapshot, "model": manifest["embedding"],
        "splitter": SPLITTER_VERSION, "query_prefix": QUERY_PREFIX,
        "normalized": True, "model_max_tokens": model.max_seq_length,
    }
    if args.command == "preview":
        report.update({
            "document_count": len(documents), "chunk_count": len(chunks),
            "model_max_tokens": model.max_seq_length,
            "chunks": [dict(
                citation=chunk.doc_id + "#" + chunk.chunk_id,
                section=chunk.section, source_path=chunk.source_path,
                source_range=[chunk.char_start, chunk.char_end],
                tokens=token_count(model, chunk.embedding_text),
                kind=chunk.kind, review_status=chunk.review_status,
            ) for chunk in chunks],
        })
    elif args.command == "ingest":
        report.update(ingest(manifest, snapshot, model, chunks))
    else:
        query = VERIFY_QUERY if args.command == "verify" else args.query
        hits = retrieve(manifest, snapshot, model, chunks, query, args.top_k)
        report.update({"query": query, "top_k": args.top_k, "results": hits})
        if args.command == "verify":
            checks = check_evidence(documents, hits)
            report["evidence_checks"] = checks
            report["passed"] = all(check["covered_by"] for check in checks)
            report["scope"] = "单条固定查询的两处原文证据覆盖，不是全量召回评测或根因确认"
    output = json.dumps(report, ensure_ascii=False, indent=2)
    if args.output:
        args.output.write_text(output + "\n", encoding="utf-8")
    print(output)
    return 1 if report.get("passed") is False else 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as error:
        # 不打印连接参数或异常堆栈，密码只用于驱动建立连接。
        message = getattr(getattr(error, "diag", None), "message_primary", None)
        if message is None:
            message = str(error) if isinstance(error, (ValueError, ImportError)) else type(error).__name__
        print(f"[错误] {message}", file=sys.stderr)
        raise SystemExit(1)
