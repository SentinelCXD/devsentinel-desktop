"""将桌面调查的用户消息和服务端实际取得的证据保存在本机。"""

from contextlib import aclosing, closing, contextmanager
import json
import os
from pathlib import Path
import sqlite3
from typing import AsyncIterator, Iterator, Sequence
from uuid import UUID

from .context import request_bytes
from .incident import IncidentContext, normalize_incident_context
from .incident_store import bind_incident_context, ensure_incident_tables, IncidentContextConflict, incident_events
from .loop import CONTEXT_MAX_BYTES, agent_loop
from .source_store import register_sources, source_ids_for_investigation, source_scope


_running: set[UUID] = set()


@contextmanager
def _open_db() -> Iterator[sqlite3.Connection]:
    root = Path(os.getenv("DEVSENTINEL_DATA_DIR") or Path.home() / ".devsentinel")
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    with closing(sqlite3.connect(root / "investigations.sqlite3")) as db:
        db.row_factory = sqlite3.Row
        db.execute("""
            CREATE TABLE IF NOT EXISTS investigation_turns (
                sequence INTEGER PRIMARY KEY,
                investigation_id TEXT NOT NULL,
                turn_id TEXT NOT NULL,
                messages TEXT NOT NULL,
                UNIQUE (investigation_id, turn_id)
            )
        """)
        ensure_incident_tables(db)
        yield db


def _save_turn(db: sqlite3.Connection, case_id: str, turn_id: str, messages: list[dict],
               incident_context: IncidentContext | None = None, *, legacy: bool = False,
               attachments: Sequence[dict] = ()) -> IncidentContext | None:
    """整轮原子更新，保留初次插入时的会话顺序。"""
    with db:
        context = bind_incident_context(db, case_id, turn_id, incident_context, legacy=legacy)
        if attachments:
            register_sources(case_id, attachments, connection=db)
        db.execute("""
            INSERT INTO investigation_turns (investigation_id, turn_id, messages)
            VALUES (?, ?, ?)
            ON CONFLICT (investigation_id, turn_id) DO UPDATE SET messages = excluded.messages
        """, (case_id, turn_id, json.dumps(messages, ensure_ascii=False)))
    return context


def _error(code: str, message: str, retryable: bool = False) -> dict:
    return {"type": "error", "code": code, "message": message, "retryable": retryable}


async def investigate(question: str, metadata: object, *, collaboration: bool = False,
                      incident_context: IncidentContext | dict | None = None,
                      source_ids: Sequence[str] = (), attachments: Sequence[dict] = ()) -> AsyncIterator[dict]:
    """仅接受桌面端的调查和提问标识，工具记录始终由服务端填入。"""
    try:
        if not isinstance(metadata, dict):
            raise ValueError
        investigation_id = UUID(str(metadata.get("id")))
        turn_id = UUID(str(metadata.get("turn_id")))
        if investigation_id.version != 4 or turn_id.version != 4:
            raise ValueError
    except ValueError:
        yield _error("investigation_invalid", "调查标识无效，请新开调查。")
        return

    try:
        requested_context = normalize_incident_context(incident_context)
    except ValueError:
        yield _error("incident_context_invalid", "事故上下文无效，请检查字段、时间和输入长度。")
        return

    if not isinstance(question, str) or not question.strip():
        yield _error("input_required", "请输入故障描述或要追问的问题。")
        return
    user_message = {"role": "user", "content": question}
    try:
        if request_bytes([user_message], []) > CONTEXT_MAX_BYTES:
            yield _error("input_too_long", "故障描述超过上下文容量，请缩短后再发送。")
            return
    except UnicodeEncodeError:
        yield _error("input_invalid", "故障描述包含无法读取的字符，请编辑后再发送。")
        return

    case_key, turn_key = str(investigation_id), str(turn_id)
    if investigation_id in _running:
        yield _error("investigation_busy", "当前调查还有一轮正在处理，请稍后重试。", retryable=True)
        return
    _running.add(investigation_id)
    try:
        with _open_db() as db:
            turns = {key: json.loads(messages) for key, messages in db.execute("""
                SELECT turn_id, messages FROM investigation_turns
                WHERE investigation_id = ? ORDER BY sequence
            """, (case_key,))}
            if not turns and turn_id != investigation_id:
                yield _error("investigation_expired", "找不到此调查的证据记录，请新开调查。")
                return
            turn = turns.get(turn_key)
            if turn is not None:
                if turn[0]["content"] != question or turn_key != next(reversed(turns)):
                    yield _error("investigation_turn_invalid", "请重新发送要追问的内容。")
                    return
                last = turn[-1]
                with db:
                    context = bind_incident_context(db, case_key, turn_key, requested_context, legacy=True)
                if last["role"] == "assistant" and not last.get("tool_calls"):
                    if context is not None:
                        for event in incident_events(case_key, turn_key, context):
                            yield event
                    yield {"type": "content", "text": last["content"]}
                    return
            else:
                turn = [user_message]
                context = _save_turn(db, case_key, turn_key, turn, requested_context,
                                     legacy=bool(turns), attachments=attachments)

            history = [message for key, prior in turns.items() if key != turn_key for message in prior]
            saved_length = len(turn)
            authorized_ids = tuple(source_ids) or source_ids_for_investigation(case_key)
            if collaboration or context is not None:
                from .orchestrator import run_diagnosis

                stream = run_diagnosis(question, investigation_id=case_key, run_id=turn_key,
                                       history=history, turn=turn, incident_context=context,
                                       collaboration=collaboration, source_ids=authorized_ids)
            else:
                # 仅附日志的单 Agent 也要保存 E-*，同时保持原有的 content → done 事件顺序。
                runtime = None
                if authorized_ids:
                    from .orchestrator import runtime_for

                    runtime = runtime_for(case_key, turn_key, question, collaboration=False, source_ids=authorized_ids)
                stream = agent_loop(
                    question,
                    history=history,
                    turn=turn,
                    runtime=runtime,
                    incident_context=context,
                    source_ids=authorized_ids,
                    run_id=turn_key,
                )
            with source_scope(authorized_ids):
                async with aclosing(stream) as events:
                    async for event in events:
                        if len(turn) != saved_length:
                            # 工具调用和回填作为完整一组保存，客户端收到事件时已可恢复。
                            _save_turn(db, case_key, turn_key, turn)
                            saved_length = len(turn)
                        yield event
    except IncidentContextConflict as exc:
        yield _error("incident_context_conflict", str(exc))
    except (OSError, sqlite3.Error, json.JSONDecodeError):
        yield _error("investigation_storage", "本机调查记录暂时无法读取或保存。", retryable=True)
    finally:
        _running.discard(investigation_id)
