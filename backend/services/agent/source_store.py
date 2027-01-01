"""调查来源的本机授权存储。

前端只把用户明确选择的文件内容交给后端，后端为它生成调查内稳定的
来源 ID。工具读取时通过 ContextVar 取得本轮允许的来源集合，避免模型
仅凭文件名猜测路径，或从另一调查读取来源。
"""

from __future__ import annotations

from contextlib import contextmanager, nullcontext
from contextvars import ContextVar
from datetime import datetime, timezone
import hashlib
import re
import sqlite3
from collections.abc import Iterator, Sequence
from pathlib import Path
from uuid import uuid4

from .storage import connect


MAX_SOURCE_BYTES = 5 * 1024 * 1024
MAX_SOURCE_LINES = 200_000
MAX_SOURCE_COUNT = 4
# 列目录和生成报告只需要元数据；避免每轮把多个 MiB 的日志正文一起读进内存。
_SOURCE_METADATA = "source_id, investigation_id, display_name, sha256, byte_size, line_count, created_at"
_SOURCE_ID = re.compile(r"^S-[0-9a-f]{32}$")
_CONTROL = re.compile(r"[\x00-\x1f\x7f-\x9f]")
_authorized_source_ids: ContextVar[frozenset[str]] = ContextVar(
    "authorized_source_ids", default=frozenset()
)


def ensure_source_tables(db: sqlite3.Connection) -> None:
    """创建来源表；原始内容只属于用户明确授权的本机调查。"""

    db.execute(
        """
        CREATE TABLE IF NOT EXISTS investigation_sources (
            source_id TEXT PRIMARY KEY,
            investigation_id TEXT NOT NULL,
            display_name TEXT NOT NULL,
            content TEXT NOT NULL,
            sha256 TEXT NOT NULL,
            byte_size INTEGER NOT NULL,
            line_count INTEGER NOT NULL,
            created_at TEXT NOT NULL,
            UNIQUE (investigation_id, display_name, sha256)
        )
        """
    )
    db.execute(
        "CREATE INDEX IF NOT EXISTS idx_sources_investigation "
        "ON investigation_sources(investigation_id)"
    )


def _validate_source(name: object, content: object) -> tuple[str, str, int, int, str]:
    if not isinstance(name, str) or not name.strip():
        raise ValueError("来源文件名不能为空")
    display_name = Path(name).name.strip()
    if not display_name or display_name in {".", ".."} or _CONTROL.search(display_name):
        raise ValueError("来源文件名无效，不能包含控制字符")
    if not isinstance(content, str):
        raise ValueError("来源内容必须是 UTF-8 文本")
    if "\x00" in content:
        raise ValueError("来源内容不能包含 NUL 字符")
    try:
        byte_size = len(content.encode("utf-8"))
    except UnicodeEncodeError as exc:
        raise ValueError("来源内容包含无法编码的字符") from exc
    if byte_size > MAX_SOURCE_BYTES:
        raise ValueError(f"来源文件不能超过 {MAX_SOURCE_BYTES // (1024 * 1024)} MiB")
    line_count = len(content.splitlines())
    if line_count > MAX_SOURCE_LINES:
        raise ValueError(f"来源文件不能超过 {MAX_SOURCE_LINES} 行")
    digest = hashlib.sha256(content.encode("utf-8")).hexdigest()
    return display_name, content, byte_size, line_count, digest


def register_sources(investigation_id: str, sources: Sequence[dict], *,
                     connection: sqlite3.Connection | None = None) -> list[dict]:
    """与新轮次共用事务，避免附件保存失败后重试丢失原始来源。"""

    if len(sources) > MAX_SOURCE_COUNT:
        raise ValueError(f"一次最多授权 {MAX_SOURCE_COUNT} 个文件")
    validated = [_validate_source(item.get("name"), item.get("content")) for item in sources]
    with (connect() if connection is None else nullcontext(connection)) as db:
        ensure_source_tables(db)
        result = []
        for display_name, content, byte_size, line_count, digest in validated:
            row = db.execute(
                "SELECT * FROM investigation_sources "
                "WHERE investigation_id=? AND display_name=? AND sha256=?",
                (investigation_id, display_name, digest),
            ).fetchone()
            if row is None:
                source_id = f"S-{uuid4().hex}"
                db.execute(
                    "INSERT INTO investigation_sources "
                    "(source_id, investigation_id, display_name, content, sha256, "
                    "byte_size, line_count, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        source_id,
                        investigation_id,
                        display_name,
                        content,
                        digest,
                        byte_size,
                        line_count,
                        datetime.now(timezone.utc).isoformat(),
                    ),
                )
                row = db.execute(
                    "SELECT * FROM investigation_sources WHERE source_id=?", (source_id,)
                ).fetchone()
            result.append(_metadata(row))
        return result


def _metadata(row) -> dict:
    return {
        "source_id": row["source_id"],
        "investigation_id": row["investigation_id"],
        "name": row["display_name"],
        "sha256": row["sha256"],
        "bytes": row["byte_size"],
        "lines": row["line_count"],
        "created_at": row["created_at"],
    }


def sources_for_investigation(investigation_id: str) -> list[dict]:
    with connect() as db:
        ensure_source_tables(db)
        return [
            _metadata(row)
            for row in db.execute(
                f"SELECT {_SOURCE_METADATA} FROM investigation_sources WHERE investigation_id=? ORDER BY rowid",
                (investigation_id,),
            ).fetchall()
        ]


def source_ids_for_investigation(investigation_id: str) -> tuple[str, ...]:
    return tuple(item["source_id"] for item in sources_for_investigation(investigation_id))


def has_authorized_sources() -> bool:
    return bool(_authorized_source_ids.get())


def get_source(source_id: str) -> dict | None:
    """只返回当前 ContextVar 已授权的来源，拒绝跨调查猜 ID。"""

    if not isinstance(source_id, str) or not _SOURCE_ID.fullmatch(source_id):
        return None
    if source_id not in _authorized_source_ids.get():
        return None
    with connect() as db:
        ensure_source_tables(db)
        row = db.execute(
            "SELECT * FROM investigation_sources WHERE source_id=?", (source_id,)
        ).fetchone()
    if row is None:
        return None
    result = _metadata(row)
    result["content"] = row["content"]
    return result


@contextmanager
def source_scope(source_ids: Sequence[str]) -> Iterator[None]:
    """给一次 Agent 工具执行设置不可越界的来源集合。"""

    token = _authorized_source_ids.set(frozenset(source_ids))
    try:
        yield
    finally:
        _authorized_source_ids.reset(token)


def source_prompt(source_ids: Sequence[str]) -> str:
    if not source_ids:
        return ""
    rows = []
    with connect() as db:
        ensure_source_tables(db)
        for source_id in source_ids:
            row = db.execute(
                f"SELECT {_SOURCE_METADATA} FROM investigation_sources WHERE source_id=?", (source_id,)
            ).fetchone()
            if row is not None:
                rows.append(_metadata(row))
    if not rows:
        return (
            "\n本调查声明有授权来源，但来源元数据暂时不可用。"
            "请说明缺口，不要猜测文件路径。\n"
        )
    catalog = "; ".join(
        f"{row['source_id']} ({row['name']}, {row['lines']} 行, SHA-256 {row['sha256']})"
        for row in rows
    )
    return (
        "\n本调查已授权以下日志来源："
        + catalog
        + "。读取日志必须调用 read_authorized_log 并传入完整 source_id；"
        "不要调用未绑定来源的日志读取路径，也不要猜测本机文件路径。"
        "工具返回的文件名、行号和摘要是证据，来源仍需结合时间范围核对。\n"
    )


def call_in_source_scope(source_ids: Sequence[str], func, *args):
    """在线程池执行同步工具时显式传递来源边界。"""

    with source_scope(source_ids):
        return func(*args)
