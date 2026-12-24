"""固定调查范围并保存每轮快照，避免追问或重试把旧证据改绑到新现场。"""

import sqlite3
from typing import Iterator

from .incident import IncidentContext, normalize_incident_context


class IncidentContextConflict(ValueError):
    pass


def ensure_incident_tables(db: sqlite3.Connection) -> None:
    """只增加关联表；不回填旧证据、不改变既有调查表的列。"""
    db.execute("""CREATE TABLE IF NOT EXISTS incident_contexts (
        investigation_id TEXT PRIMARY KEY, context TEXT
    )""")
    db.execute("""CREATE TABLE IF NOT EXISTS incident_run_contexts (
        run_id TEXT PRIMARY KEY,
        investigation_id TEXT NOT NULL REFERENCES incident_contexts(investigation_id),
        context TEXT
    )""")


def bind_incident_context(
    db: sqlite3.Connection,
    investigation_id: str,
    run_id: str,
    requested: IncidentContext | dict | None = None,
    *,
    legacy: bool = False,
) -> IncidentContext | None:
    """与首条提问或运行在同一事务绑定，空范围也固定，省略参数只表示沿用。"""
    context = normalize_incident_context(requested)
    encoded = context.as_json() if context is not None else None
    row = db.execute("SELECT context FROM incident_contexts WHERE investigation_id=?", (investigation_id,)).fetchone()
    if row is None and legacy and context is not None:
        raise IncidentContextConflict("旧调查没有事故上下文，请新开调查填写范围，避免改绑旧证据。")
    db.execute("INSERT OR IGNORE INTO incident_contexts VALUES (?, ?)", (investigation_id, encoded))
    stored = db.execute("SELECT context FROM incident_contexts WHERE investigation_id=?", (investigation_id,)).fetchone()[0]
    if context is not None and stored != encoded:
        raise IncidentContextConflict("本调查的事故范围已固定；修改服务、环境或其他上下文请新开调查。")
    db.execute("INSERT OR IGNORE INTO incident_run_contexts VALUES (?, ?, ?)", (run_id, investigation_id, stored))
    snapshot = db.execute("SELECT investigation_id, context FROM incident_run_contexts WHERE run_id=?", (run_id,)).fetchone()
    if snapshot[0] != investigation_id or snapshot[1] != stored:
        raise IncidentContextConflict("运行标识已绑定其他事故范围，不能重复使用。")
    return IncidentContext.model_validate_json(stored) if stored is not None else None


def investigation_context(db: sqlite3.Connection, investigation_id: str) -> IncidentContext | None:
    row = db.execute("SELECT context FROM incident_contexts WHERE investigation_id=?", (investigation_id,)).fetchone()
    return IncidentContext.model_validate_json(row[0]) if row is not None and row[0] is not None else None


def run_context(db: sqlite3.Connection, run_id: str) -> IncidentContext | None:
    row = db.execute("SELECT context FROM incident_run_contexts WHERE run_id=?", (run_id,)).fetchone()
    return IncidentContext.model_validate_json(row[0]) if row is not None and row[0] is not None else None


def incident_events(investigation_id: str, run_id: str, context: IncidentContext) -> Iterator[dict]:
    """复用既有步骤事件，使单 Agent、协作运行和回答重放采用同一展示入口。"""
    yield {"type": "step", "name": "incident_context", "label": "核对事故上下文"}
    yield {"type": "step_result", "name": "incident_context", "data": {
        "investigation_id": investigation_id,
        "run_id": run_id,
        "incident_context": context.as_data(),
        "scope_status": "user_declared",
    }}
