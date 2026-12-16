"""保存工具实际返回的受限正文，使摘要和模型上下文裁剪后仍可追溯。"""

import json
from uuid import uuid4

from .storage import connect


class EvidenceStore:
    def __init__(self) -> None:
        with connect() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS diagnosis_runs (
                    run_id TEXT PRIMARY KEY, investigation_id TEXT NOT NULL, question TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_runs_investigation ON diagnosis_runs(investigation_id);
                CREATE TABLE IF NOT EXISTS diagnosis_evidence (
                    evidence_id TEXT PRIMARY KEY,
                    run_id TEXT NOT NULL REFERENCES diagnosis_runs(run_id),
                    tool_call_id TEXT NOT NULL, tool TEXT NOT NULL, args TEXT NOT NULL,
                    observation TEXT NOT NULL,
                    UNIQUE(run_id, tool_call_id)
                );
                CREATE TABLE IF NOT EXISTS diagnosis_usage (
                    request_id TEXT PRIMARY KEY, run_id TEXT NOT NULL REFERENCES diagnosis_runs(run_id),
                    stage TEXT NOT NULL, prompt_tokens INTEGER, completion_tokens INTEGER,
                    total_tokens INTEGER, seconds REAL NOT NULL, error TEXT
                );
                CREATE TABLE IF NOT EXISTS completed_investigations (
                    run_id TEXT NOT NULL REFERENCES diagnosis_runs(run_id),
                    task_key TEXT NOT NULL, result TEXT NOT NULL,
                    PRIMARY KEY(run_id, task_key)
                );
            """)

    def start(self, investigation_id: str, run_id: str, question: str) -> None:
        with connect() as db:
            db.execute("INSERT OR IGNORE INTO diagnosis_runs VALUES (?, ?, ?)",
                       (run_id, investigation_id, question))
            row = db.execute("SELECT * FROM diagnosis_runs WHERE run_id=?", (run_id,)).fetchone()
            if row["investigation_id"] != investigation_id or row["question"] != question:
                raise ValueError("运行标识已绑定其他调查或问题")

    def capture(self, run_id: str, call_id: str, tool: str, args: dict, observation: str) -> dict:
        encoded = json.dumps(args, ensure_ascii=False, sort_keys=True)
        with connect() as db:
            db.execute("INSERT OR IGNORE INTO diagnosis_evidence VALUES (?, ?, ?, ?, ?, ?)",
                       (f"E-{uuid4().hex}", run_id, call_id, tool, encoded, observation))
            row = db.execute("SELECT * FROM diagnosis_evidence WHERE run_id=? AND tool_call_id=?",
                             (run_id, call_id)).fetchone()
            if (row["tool"], row["args"], row["observation"]) != (tool, encoded, observation):
                raise ValueError("同一证据调用不能改绑正文")
            return self._evidence(row)

    @staticmethod
    def _evidence(row) -> dict:
        result = dict(row)
        result["args"] = json.loads(result["args"])
        result["source"] = result["tool"] + " " + json.dumps(result["args"], ensure_ascii=False)
        return result

    def evidence(self, investigation_id: str) -> list[dict]:
        with connect() as db:
            rows = db.execute("""SELECT e.* FROM diagnosis_evidence e JOIN diagnosis_runs r USING(run_id)
                                 WHERE r.investigation_id=? ORDER BY e.rowid""", (investigation_id,)).fetchall()
            return [self._evidence(row) for row in rows]

    def get(self, investigation_id: str, evidence_id: str) -> dict | None:
        with connect() as db:
            row = db.execute("""SELECT e.* FROM diagnosis_evidence e JOIN diagnosis_runs r USING(run_id)
                                WHERE r.investigation_id=? AND e.evidence_id=?""",
                             (investigation_id, evidence_id)).fetchone()
            return self._evidence(row) if row else None

    def run(self, investigation_id: str, run_id: str) -> dict | None:
        with connect() as db:
            row = db.execute("SELECT * FROM diagnosis_runs WHERE investigation_id=? AND run_id=?",
                             (investigation_id, run_id)).fetchone()
            return dict(row) if row else None

    def runs(self, investigation_id: str) -> list[dict]:
        with connect() as db:
            return [dict(row) for row in db.execute(
                "SELECT * FROM diagnosis_runs WHERE investigation_id=? ORDER BY rowid", (investigation_id,))]

    def record_usage(self, run_id: str, request_id: str, stage: str, usage: dict, seconds: float,
                     error: str | None = None) -> None:
        with connect() as db:
            db.execute("""INSERT INTO diagnosis_usage VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                          ON CONFLICT(request_id) DO UPDATE SET prompt_tokens=excluded.prompt_tokens,
                          completion_tokens=excluded.completion_tokens, total_tokens=excluded.total_tokens,
                          seconds=excluded.seconds, error=excluded.error""",
                       (request_id, run_id, stage, usage.get("prompt_tokens"),
                        usage.get("completion_tokens"), usage.get("total_tokens"), seconds, error))

    def usage(self, run_id: str) -> dict:
        with connect() as db:
            calls = [dict(row) for row in db.execute(
                "SELECT * FROM diagnosis_usage WHERE run_id=? ORDER BY rowid", (run_id,))]
        complete = all(row["total_tokens"] is not None and not row["error"] for row in calls)
        total = sum(row["total_tokens"] or 0 for row in calls)
        return {"known_total_tokens": total, "total_tokens": total if complete else None,
                "usage_complete": complete, "sdk_requests": len(calls), "calls": calls}

    def completed(self, run_id: str, task_key: str) -> dict | None:
        with connect() as db:
            row = db.execute("SELECT result FROM completed_investigations WHERE run_id=? AND task_key=?",
                             (run_id, task_key)).fetchone()
            return json.loads(row[0]) if row else None

    def finish(self, run_id: str, task_key: str, result: dict) -> None:
        with connect() as db:
            db.execute("INSERT OR IGNORE INTO completed_investigations VALUES (?, ?, ?)",
                       (run_id, task_key, json.dumps(result, ensure_ascii=False)))
