"""调查运行的持久化生命周期。

运行状态和 SSE 连接分开保存。这样浏览器断线只会失去订阅，不会让服务端
忘记已经取得的证据；同一运行也能按事件序号恢复，而不需要再次调用模型。
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Callable
from contextlib import aclosing
from datetime import datetime, timezone
import hashlib
import json
import os
import sqlite3
from typing import Any

from .incident import IncidentContext
from .incident_store import ensure_incident_tables
from .storage import connect


ACTIVE_STATUSES = frozenset({"queued", "running", "awaiting_approval", "stopping"})
TERMINAL_STATUSES = frozenset({"completed", "failed", "limited", "stopped", "cancelled", "interrupted"})
RUN_STATUSES = ACTIVE_STATUSES | TERMINAL_STATUSES
RETRYABLE_STATUSES = frozenset({"failed", "stopped", "interrupted"})


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def _stop_error(kind: str) -> dict:
    cancelled = kind == "cancelled"
    return {
        "type": "error",
        "code": "run_cancelled" if cancelled else "run_stopped",
        "message": "本轮已取消，已保留此前取得的调查资料。" if cancelled
                   else "本轮已停止，已保留此前取得的调查资料。",
        "retryable": not cancelled,
    }


def ensure_run_tables() -> None:
    """创建增量表；旧版本的 diagnosis_runs 表无需迁移列。"""

    with connect() as db:
        db.executescript(
            """
            CREATE TABLE IF NOT EXISTS agent_run_state (
                run_id TEXT PRIMARY KEY,
                investigation_id TEXT NOT NULL,
                question TEXT NOT NULL,
                status TEXT NOT NULL,
                attempt INTEGER NOT NULL DEFAULT 1,
                stop_requested INTEGER NOT NULL DEFAULT 0,
                stop_kind TEXT,
                error_code TEXT,
                error_message TEXT,
                started_at TEXT,
                updated_at TEXT NOT NULL,
                finished_at TEXT,
                owner_pid INTEGER,
                last_event_seq INTEGER NOT NULL DEFAULT 0
            );
            CREATE INDEX IF NOT EXISTS idx_agent_run_investigation
                ON agent_run_state(investigation_id, updated_at);
            CREATE TABLE IF NOT EXISTS agent_run_events (
                run_id TEXT NOT NULL REFERENCES agent_run_state(run_id),
                sequence INTEGER NOT NULL,
                event TEXT NOT NULL,
                created_at TEXT NOT NULL,
                PRIMARY KEY (run_id, sequence)
            );
            CREATE TABLE IF NOT EXISTS agent_run_approvals (
                approval_id TEXT PRIMARY KEY,
                run_id TEXT NOT NULL REFERENCES agent_run_state(run_id),
                state TEXT NOT NULL,
                created_at TEXT NOT NULL,
                resolved_at TEXT
            );
            CREATE INDEX IF NOT EXISTS idx_agent_run_approval_run
                ON agent_run_approvals(run_id, state);
            CREATE TABLE IF NOT EXISTS agent_run_actions (
                run_id TEXT NOT NULL REFERENCES agent_run_state(run_id),
                action_key TEXT NOT NULL,
                tool TEXT NOT NULL,
                args TEXT NOT NULL,
                state TEXT NOT NULL,
                result TEXT,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                PRIMARY KEY (run_id, action_key)
            );
            """
        )


def _public_state(row) -> dict:
    if row is None:
        return {}
    result = dict(row)
    result["stop_requested"] = bool(result["stop_requested"])
    result["last_event_seq"] = int(result["last_event_seq"])
    return result


class RunStore:
    """对运行状态、事件和审批做小事务操作。"""

    def state(self, run_id: str, investigation_id: str | None = None) -> dict | None:
        ensure_run_tables()
        with connect() as db:
            if investigation_id is None:
                row = db.execute(
                    "SELECT * FROM agent_run_state WHERE run_id=?", (run_id,)
                ).fetchone()
            else:
                row = db.execute(
                    "SELECT * FROM agent_run_state WHERE run_id=? AND investigation_id=?",
                    (run_id, investigation_id),
                ).fetchone()
            return _public_state(row) if row else None

    def list(self, investigation_id: str) -> list[dict]:
        ensure_run_tables()
        with connect() as db:
            return [
                _public_state(row)
                for row in db.execute(
                    "SELECT * FROM agent_run_state WHERE investigation_id=? ORDER BY started_at, rowid",
                    (investigation_id,),
                )
            ]

    def begin(self, investigation_id: str, run_id: str, question: str,
              *, resume_after: int = 0, incident_context: IncidentContext | None = None) -> dict:
        """创建运行或为失败运行开启下一次尝试。

        返回值里的 ``stream_after`` 是本次订阅应使用的事件游标。失败重试只
        发送新尝试的事件，已经发给客户端的事件不会再次堆叠到时间线上。
        """

        ensure_run_tables()
        now = _now()
        with connect() as db:
            # 两个请求同时重试时只有一个能把终态改为 queued。
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                "SELECT * FROM agent_run_state WHERE run_id=?", (run_id,)
            ).fetchone()
            if resume_after and (row is None or resume_after > row["last_event_seq"]):
                raise ValueError("事件游标不属于当前运行，请重新读取运行状态")
            if row is not None:
                if row["investigation_id"] != investigation_id or row["question"] != question:
                    raise ValueError("运行标识已绑定其他调查或问题")
                if incident_context is not None:
                    # 已完成的轮次不会再进入 investigate，也要遵守原有范围绑定。
                    ensure_incident_tables(db)
                    snapshot = db.execute(
                        "SELECT context FROM incident_run_contexts WHERE run_id=?", (run_id,)
                    ).fetchone()
                    if snapshot and snapshot["context"] != incident_context.as_json():
                        raise ValueError("运行标识已绑定其他事故范围，不能重复使用")
                old = _public_state(row)
                if resume_after or old["status"] not in RETRYABLE_STATUSES:
                    # 每次尝试以 done 分界。重复订阅从当前尝试开头补发，不能让
                    # 上次失败的 error/done 提前截断这次 SSE，也不能跳过待审批事件。
                    end = old["last_event_seq"] - int(old["status"] in TERMINAL_STATUSES)
                    boundary = db.execute(
                        "SELECT COALESCE(MAX(sequence), 0) FROM agent_run_events "
                        "WHERE run_id=? AND sequence<=? AND event=?",
                        (run_id, end, _json({"type": "done"})),
                    ).fetchone()[0]
                    return {"state": old, "stream_after": max(boundary, resume_after), "start": False}
                stream_after = old["last_event_seq"]
                db.execute(
                    """
                    UPDATE agent_run_state
                    SET status='queued', attempt=attempt+1, stop_requested=0,
                        stop_kind=NULL, error_code=NULL, error_message=NULL,
                        started_at=?, updated_at=?, finished_at=NULL,
                        owner_pid=?
                    WHERE run_id=?
                    """,
                    (now, now, os.getpid(), run_id),
                )
                db.execute(
                    "UPDATE agent_run_approvals SET state='invalidated', resolved_at=? "
                    "WHERE run_id=? AND state='pending'",
                    (now, run_id),
                )
                updated = db.execute(
                    "SELECT * FROM agent_run_state WHERE run_id=?", (run_id,)
                ).fetchone()
                return {"state": _public_state(updated), "stream_after": stream_after, "start": True}

            db.execute(
                """
                INSERT INTO agent_run_state
                    (run_id, investigation_id, question, status, started_at, updated_at, owner_pid)
                VALUES (?, ?, ?, 'queued', ?, ?, ?)
                """,
                (run_id, investigation_id, question, now, now, os.getpid()),
            )
            created = db.execute(
                "SELECT * FROM agent_run_state WHERE run_id=?", (run_id,)
            ).fetchone()
            return {"state": _public_state(created), "stream_after": 0, "start": True}

    def mark_running(self, run_id: str) -> None:
        self._transition(run_id, "queued", "running")

    def mark_awaiting_approval(self, run_id: str) -> None:
        self._transition(run_id, "running", "awaiting_approval")

    def mark_running_after_approval(self, run_id: str) -> None:
        self._transition(run_id, "awaiting_approval", "running")

    def _transition(self, run_id: str, previous: str, status: str) -> None:
        ensure_run_tables()
        with connect() as db:
            db.execute(
                "UPDATE agent_run_state SET status=?, updated_at=? "
                "WHERE run_id=? AND status=? AND stop_requested=0",
                (status, _now(), run_id, previous),
            )

    def finish(self, run_id: str, status: str = "completed",
               *, error_code: str | None = None, error_message: str | None = None,
               error_event: dict | None = None) -> dict | None:
        """终态、最后一条错误和 done 一起提交，慢订阅者不参与事务。"""
        if status not in TERMINAL_STATUSES:
            raise ValueError(f"结束状态无效：{status}")
        ensure_run_tables()
        with connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                "SELECT * FROM agent_run_state WHERE run_id=?", (run_id,)
            ).fetchone()
            if row is None:
                return None
            if row["status"] in TERMINAL_STATUSES:
                return _public_state(row)
            self._finish(db, row, status, error_event, error_code, error_message)
            return _public_state(db.execute(
                "SELECT * FROM agent_run_state WHERE run_id=?", (run_id,)
            ).fetchone())

    @staticmethod
    def _finish(db: sqlite3.Connection, row: sqlite3.Row, status: str,
                error: dict | None, code: str | None = None, message: str | None = None) -> None:
        now, run_id, sequence = _now(), row["run_id"], row["last_event_seq"]
        if row["stop_requested"]:
            status = row["stop_kind"] or "stopped"
        if status in {"stopped", "cancelled"}:
            error = _stop_error(status)
        if error:
            code, message = error.get("code"), error.get("message")
        for event in (error, {"type": "done"}):
            if event is None:
                continue
            sequence += 1
            db.execute("INSERT INTO agent_run_events VALUES (?, ?, ?, ?)",
                       (run_id, sequence, _json(event), now))
        db.execute(
            "UPDATE agent_run_state SET status=?, error_code=?, error_message=?, "
            "finished_at=?, updated_at=?, last_event_seq=? WHERE run_id=?",
            (status, code, message, now, now, sequence, run_id),
        )
        db.execute(
            "UPDATE agent_run_approvals SET state='invalidated', resolved_at=? "
            "WHERE run_id=? AND state='pending'", (now, run_id),
        )

    def request_stop(self, run_id: str, *, kind: str = "stopped") -> dict | None:
        """幂等记录停止或取消请求，并让该运行的待审批项失效。"""

        if kind not in {"stopped", "cancelled"}:
            raise ValueError("停止类型必须是 stopped 或 cancelled")
        ensure_run_tables()
        now = _now()
        with connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                "SELECT * FROM agent_run_state WHERE run_id=?", (run_id,)
            ).fetchone()
            if row is None:
                return None
            if row["status"] in TERMINAL_STATUSES or row["stop_requested"]:
                return _public_state(row)
            db.execute(
                """
                UPDATE agent_run_state
                SET status='stopping', stop_requested=1, stop_kind=?,
                    updated_at=?
                WHERE run_id=?
                """,
                (kind, now, run_id),
            )
            db.execute(
                "UPDATE agent_run_approvals SET state='invalidated', resolved_at=? "
                "WHERE run_id=? AND state='pending'",
                (now, run_id),
            )
            return _public_state(
                db.execute("SELECT * FROM agent_run_state WHERE run_id=?", (run_id,)).fetchone()
            )

    def should_stop(self, run_id: str) -> bool:
        state = self.state(run_id)
        return bool(state and state["stop_requested"])

    def append_event(self, run_id: str, event: dict) -> int | None:
        """事件和对应的运行状态同时可见，停止请求生效后只允许写入终态。"""
        ensure_run_tables()
        now = _now()
        with connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                "SELECT last_event_seq, status FROM agent_run_state WHERE run_id=?", (run_id,)
            ).fetchone()
            if row is None:
                raise ValueError("运行不存在")
            if row["status"] in TERMINAL_STATUSES:
                raise ValueError("运行已经结束")
            status = row["status"]
            if status == "stopping":
                return None
            kind = event.get("type")
            if kind == "approval_required" and status == "running":
                status = "awaiting_approval"
            elif status == "awaiting_approval" and kind in {"tool_result", "step", "content", "error"}:
                status = "running"
            sequence = row["last_event_seq"] + 1
            db.execute(
                "INSERT INTO agent_run_events VALUES (?, ?, ?, ?)",
                (run_id, sequence, _json(event), now),
            )
            db.execute(
                "UPDATE agent_run_state SET last_event_seq=?, updated_at=?, status=? WHERE run_id=?",
                (sequence, now, status, run_id),
            )
            return sequence

    def events(self, run_id: str, *, after: int = 0) -> list[dict]:
        ensure_run_tables()
        with connect() as db:
            return self._events(db, run_id, after)

    def snapshot(self, investigation_id: str, run_id: str, *, after: int = 0) -> dict | None:
        """状态和事件共享同一读事务，避免补取游标落在两个不同的版本上。"""
        ensure_run_tables()
        with connect() as db:
            db.execute("BEGIN")
            row = db.execute(
                "SELECT * FROM agent_run_state WHERE run_id=? AND investigation_id=?",
                (run_id, investigation_id),
            ).fetchone()
            if row is None:
                return None
            return {"run": _public_state(row), "events": self._events(db, run_id, after)}

    @staticmethod
    def _events(db: sqlite3.Connection, run_id: str, after: int) -> list[dict]:
        rows = db.execute(
            "SELECT sequence, event, created_at FROM agent_run_events "
            "WHERE run_id=? AND sequence>? ORDER BY sequence",
            (run_id, min(max(0, after), 2**63 - 1)),
        )
        result = []
        for row in rows:
            try:
                event = json.loads(row["event"])
            except json.JSONDecodeError as exc:
                # 跳过损坏的行会留下序号缺口，使订阅者反复读取同一个游标。
                raise ValueError("本机运行事件损坏，无法完整恢复。") from exc
            result.append({"sequence": row["sequence"], "event": event, "created_at": row["created_at"]})
        return result

    def register_approval(self, run_id: str, approval_id: str) -> bool:
        ensure_run_tables()
        with connect() as db:
            row = db.execute(
                "SELECT stop_requested, status FROM agent_run_state WHERE run_id=?", (run_id,)
            ).fetchone()
            if row is None or row["stop_requested"] or row["status"] in TERMINAL_STATUSES:
                return False
            db.execute(
                "INSERT OR REPLACE INTO agent_run_approvals "
                "(approval_id, run_id, state, created_at) VALUES (?, ?, 'pending', ?)",
                (approval_id, run_id, _now()),
            )
            return True

    def resolve_approval(self, approval_id: str, *, state: str = "resolved") -> bool:
        if state not in {"resolved", "expired", "invalidated"}:
            raise ValueError("审批状态无效")
        ensure_run_tables()
        with connect() as db:
            row = db.execute(
                "SELECT state FROM agent_run_approvals WHERE approval_id=?", (approval_id,)
            ).fetchone()
            if row is None or row["state"] != "pending":
                return False
            db.execute(
                "UPDATE agent_run_approvals SET state=?, resolved_at=? WHERE approval_id=?",
                (state, _now(), approval_id),
            )
            return True

    def approval_run(self, approval_id: str) -> str | None:
        ensure_run_tables()
        with connect() as db:
            row = db.execute(
                "SELECT run_id FROM agent_run_approvals WHERE approval_id=? AND state='pending'",
                (approval_id,),
            ).fetchone()
            return row["run_id"] if row else None

    def invalidate_approvals(self, run_id: str) -> None:
        ensure_run_tables()
        with connect() as db:
            db.execute(
                "UPDATE agent_run_approvals SET state='invalidated', resolved_at=? "
                "WHERE run_id=? AND state='pending'",
                (_now(), run_id),
            )

    @staticmethod
    def action_key(tool: str, args: dict) -> str:
        encoded = json.dumps(
            {"tool": tool, "args": args},
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
        return hashlib.sha256(encoded).hexdigest()

    def claim_action(self, run_id: str, tool: str, args: dict) -> dict:
        """为有副作用的工具建立稳定动作收据，避免恢复时盲目重放。"""

        ensure_run_tables()
        key = self.action_key(tool, args)
        now = _now()
        encoded = _json(args)
        with connect() as db:
            db.execute("BEGIN IMMEDIATE")
            run = db.execute(
                "SELECT status, stop_requested FROM agent_run_state WHERE run_id=?", (run_id,)
            ).fetchone()
            if run is None:
                return {"state": "untracked", "action_key": key}
            if run["stop_requested"] or run["status"] in TERMINAL_STATUSES:
                return {"state": "stopped", "action_key": key, "result": "[错误] 本轮已结束，工具未执行。"}
            inserted = db.execute(
                """
                INSERT OR IGNORE INTO agent_run_actions
                    (run_id, action_key, tool, args, state, created_at, updated_at)
                VALUES (?, ?, ?, ?, 'executing', ?, ?)
                """,
                (run_id, key, tool, encoded, now, now),
            ).rowcount
            if inserted:
                return {"state": "claimed", "action_key": key}
            row = db.execute(
                "SELECT state, result FROM agent_run_actions "
                "WHERE run_id=? AND action_key=?",
                (run_id, key),
            ).fetchone()
            if row["state"] == "executing" and row["result"] is None:
                return {
                    "state": "unknown",
                    "action_key": key,
                    "result": "[错误] 该写入动作已有一次未取得回执的执行尝试，"
                              "为避免重复写入已跳过，请人工核对目标系统。",
                }
            return {
                "state": row["state"],
                "action_key": key,
                "result": row["result"] or
                "[错误] 该写入动作已有未完成回执，为避免重复写入已跳过，请人工核对目标系统。",
            }

    def complete_action(self, run_id: str, action_key: str, result: str) -> None:
        ensure_run_tables()
        with connect() as db:
            db.execute(
                """
                UPDATE agent_run_actions
                SET state='completed', result=?, updated_at=?
                WHERE run_id=? AND action_key=? AND state='executing'
                """,
                (result, _now(), run_id, action_key),
            )

    def reconcile_stale(self) -> int:
        """服务重新启动时，把旧进程留下的活动运行标为中断。"""

        ensure_run_tables()
        with connect() as db:
            db.execute("BEGIN IMMEDIATE")
            rows = db.execute(
                "SELECT * FROM agent_run_state WHERE status IN "
                "('queued','running','awaiting_approval','stopping') "
                "AND (owner_pid IS NULL OR owner_pid != ?)",
                (os.getpid(),),
            ).fetchall()
            for row in rows:
                self._finish(db, row, "interrupted", {
                    "type": "error", "code": "server_restarted",
                    "message": "服务端重启，本轮已中断。可核对已保存的证据后重试。", "retryable": True,
                })
            return len(rows)


class RunManager:
    """把一个运行任务与多个 SSE 订阅者连接起来。"""

    def __init__(self, store: RunStore | None = None) -> None:
        self.store = store or RunStore()
        self._tasks: dict[str, asyncio.Task] = {}
        self._subscribers: dict[str, set[asyncio.Event]] = {}

    def start(
        self,
        run_id: str,
        factory: Callable[[], AsyncIterator[dict]],
    ) -> None:
        if run_id in self._tasks and not self._tasks[run_id].done():
            return
        task = asyncio.create_task(self._execute(run_id, factory))
        self._tasks[run_id] = task
        task.add_done_callback(lambda finished: self._settled(run_id, finished))

    def _notify(self, run_id: str) -> None:
        # 事件只存一次。慢连接最多积攒一个唤醒信号，断线不会阻塞执行或停止。
        for subscriber in self._subscribers.get(run_id, ()):
            subscriber.set()

    def _settled(self, run_id: str, task: asyncio.Task) -> None:
        if self._tasks.get(run_id) is not task:
            return
        self._tasks.pop(run_id)
        if task.cancelled():
            # 刚进入队列就被取消时，协程甚至没有机会进入 try/finally。
            self.store.finish(run_id, "interrupted", error_event=self._interruption())
        self._notify(run_id)

    @staticmethod
    def _interruption() -> dict:
        return {"type": "error", "code": "server_task_cancelled",
                "message": "服务端任务被中断，可重试本轮。", "retryable": True}

    async def _execute(self, run_id: str, factory: Callable[[], AsyncIterator[dict]]) -> None:
        error: dict | None = None
        terminal_error: dict | None = None
        status = "completed"
        try:
            self.store.mark_running(run_id)
            async with aclosing(factory()) as events:
                async for event in events:
                    kind = event.get("type")
                    if kind == "done" or self.store.append_event(run_id, event) is None:
                        break
                    if kind == "error":
                        error = event
                    elif kind == "step_result" and event.get("name") == "budget_summary":
                        status = "limited"
                    self._notify(run_id)
            if error:
                # 旧错误码同时覆盖用量未知和实际耗尽，不能把上游故障记为预算收尾。
                exhausted = (error.get("code") == "diagnosis_budget_stopped"
                             and "已达到父子共享 token 软预算" in error.get("message", ""))
                status = "limited" if exhausted else "failed"
        except asyncio.CancelledError:
            status = "interrupted"
            terminal_error = self._interruption()
        except Exception as exc:
            status = "failed"
            terminal_error = {
                "type": "error",
                "code": "run_failed",
                "message": f"调查任务失败：{type(exc).__name__}: {exc}",
                "retryable": True,
            }
        self.store.finish(run_id, status, error_event=terminal_error,
                          error_code=error.get("code") if error else None,
                          error_message=error.get("message") if error else None)
        self._notify(run_id)

    async def stream(self, run_id: str, *, after: int = 0) -> AsyncIterator[dict]:
        changed = asyncio.Event()
        subscribers = self._subscribers.setdefault(run_id, set())
        subscribers.add(changed)
        cursor = max(0, after)
        try:
            while True:
                changed.clear()
                rows = self.store.events(run_id, after=cursor)
                for row in rows:
                    cursor = row["sequence"]
                    event = row["event"]
                    # 事件快照保留完整历史，实时流只提示仍然有效的待办。
                    if (event.get("type") == "approval_required"
                            and self.store.approval_run(event["approval_id"]) != run_id):
                        continue
                    yield event
                    if event.get("type") == "done":
                        return
                state = self.store.state(run_id)
                if state is None:
                    return
                if cursor < state["last_event_seq"]:
                    continue
                if state["status"] in TERMINAL_STATUSES:
                    return
                await changed.wait()
        finally:
            subscribers.discard(changed)
            if not subscribers:
                self._subscribers.pop(run_id, None)

    async def stop(self, run_id: str, *, kind: str = "stopped") -> dict | None:
        state = self.store.request_stop(run_id, kind=kind)
        if state is None or state["status"] in TERMINAL_STATUSES:
            return state
        task = self._tasks.get(run_id)
        if task and not task.done():
            # 先失效审批，再取消当前循环；工具完成前的副作用无法由 asyncio
            # 强制回滚，因此写工具仍须使用自己的 action_id 幂等契约。
            try:
                from . import loop

                loop.invalidate_approvals_for_run(run_id)
            finally:
                task.cancel()
            # 即使发出停止请求的连接也断开，后台收尾仍然可以完成。
            await asyncio.shield(asyncio.gather(task, return_exceptions=True))
        else:
            self.store.finish(run_id, kind)
            self._notify(run_id)
        return self.store.state(run_id)

    async def shutdown(self) -> None:
        """关闭模型和工具连接前先结束后台任务，保留中断边界。"""
        tasks = list(self._tasks.values())
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
