"""只存明确确认的结构化案例；撤回与更正保留同一案例的版本快照。"""

from datetime import datetime, timezone
import json
import re
from uuid import uuid4

from .storage import connect


class RevisionConflict(ValueError):
    pass


class MemoryStore:
    def __init__(self) -> None:
        with connect() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS historical_cases (
                    case_id TEXT PRIMARY KEY, investigation_id TEXT NOT NULL UNIQUE,
                    revision INTEGER NOT NULL CHECK(revision>0),
                    status TEXT NOT NULL CHECK(status IN ('active','retracted')),
                    payload TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS historical_case_revisions (
                    case_id TEXT NOT NULL REFERENCES historical_cases(case_id),
                    revision INTEGER NOT NULL, snapshot TEXT NOT NULL,
                    PRIMARY KEY(case_id, revision)
                );
            """)

    @staticmethod
    def _case(row) -> dict:
        result = dict(row)
        result.update(json.loads(result.pop("payload")))
        return result

    def cases(self, *, active_only: bool = False) -> list[dict]:
        with connect() as db:
            rows = db.execute("SELECT * FROM historical_cases " +
                              ("WHERE status='active' " if active_only else "") + "ORDER BY rowid DESC").fetchall()
            return [self._case(row) for row in rows]

    def current(self, investigation_id: str) -> dict | None:
        with connect() as db:
            row = db.execute("SELECT * FROM historical_cases WHERE investigation_id=?", (investigation_id,)).fetchone()
            return self._case(row) if row else None

    def revisions(self, case_id: str) -> list[dict]:
        with connect() as db:
            return [json.loads(row[0]) for row in db.execute(
                "SELECT snapshot FROM historical_case_revisions WHERE case_id=? ORDER BY revision", (case_id,))]

    def save(self, investigation_id: str, payload: dict, expected_revision: int) -> dict:
        required = ("service", "symptom", "root_cause", "applicability", "confirmed_by", "reason")
        if any(not isinstance(payload.get(key), str) or not payload[key].strip() for key in required):
            raise ValueError("归档需要服务、症状、根因、适用条件、确认署名及原因")
        if not payload.get("evidence"):
            raise ValueError("归档需要本次现场证据")
        with connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT * FROM historical_cases WHERE investigation_id=?", (investigation_id,)).fetchone()
            current = self._case(row) if row else None
            if current and current["status"] == "active" and all(current.get(k) == v for k, v in payload.items()):
                return current
            if expected_revision != (current["revision"] if current else 0):
                raise RevisionConflict("案例版本已变化，请刷新后重新检查")
            case_id = current["case_id"] if current else f"C-{uuid4().hex}"
            revision = expected_revision + 1
            saved = {**payload, "confirmed_at": datetime.now(timezone.utc).isoformat()}
            encoded = json.dumps(saved, ensure_ascii=False)
            db.execute("""INSERT INTO historical_cases VALUES (?, ?, ?, 'active', ?)
                          ON CONFLICT(investigation_id) DO UPDATE SET
                          revision=excluded.revision, status='active', payload=excluded.payload""",
                       (case_id, investigation_id, revision, encoded))
            result = {"case_id": case_id, "investigation_id": investigation_id,
                      "revision": revision, "status": "active", **saved}
            db.execute("INSERT INTO historical_case_revisions VALUES (?, ?, ?)",
                       (case_id, revision, json.dumps(result, ensure_ascii=False)))
            return result

    def retract(self, case_id: str, expected_revision: int, actor: str, reason: str) -> dict:
        if not actor.strip() or not reason.strip():
            raise ValueError("撤回需要署名和原因")
        with connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT * FROM historical_cases WHERE case_id=?", (case_id,)).fetchone()
            if row is None:
                raise ValueError("找不到历史案例")
            current = self._case(row)
            if current["revision"] != expected_revision:
                raise RevisionConflict("案例版本已变化，请刷新后重新检查")
            saved = {**json.loads(row["payload"]), "retracted_by": actor.strip(),
                     "reason": reason.strip(), "retracted_at": datetime.now(timezone.utc).isoformat()}
            revision = expected_revision + 1
            db.execute("UPDATE historical_cases SET status='retracted', revision=?, payload=? WHERE case_id=?",
                       (revision, json.dumps(saved, ensure_ascii=False), case_id))
            result = {"case_id": case_id, "investigation_id": current["investigation_id"],
                      "revision": revision, "status": "retracted", **saved}
            db.execute("INSERT INTO historical_case_revisions VALUES (?, ?, ?)",
                       (case_id, revision, json.dumps(result, ensure_ascii=False)))
            return result

    def recall(self, question: str, investigation_id: str) -> list[dict]:
        def terms(text: str) -> set[str]:
            chunks = re.findall(r"[a-z0-9_]+|[\u4e00-\u9fff]+", text.lower())
            return {word for chunk in chunks for word in
                    ([chunk] if chunk.isascii() else [chunk[i:i+2] for i in range(max(1, len(chunk)-1))])}

        query = terms(question)
        scored = []
        for case in self.cases(active_only=True):
            if case["investigation_id"] == investigation_id:
                continue
            score = len(query & terms(case["service"] + " " + case["symptom"]))
            if score:
                scored.append((score, case))
        return [case for _, case in sorted(scored, key=lambda item: item[0], reverse=True)[:3]]
