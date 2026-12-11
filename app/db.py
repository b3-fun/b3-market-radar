from __future__ import annotations

import json
import sqlite3
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


class MarketStore:
    """SQLite persistence layer (WAL mode, synchronous=NORMAL) for snapshots, briefs, and SSE event logs."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path
        self._lock = threading.RLock()
        self._conn: sqlite3.Connection | None = None

    def init(self) -> None:
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        with self._lock:
            conn = sqlite3.connect(
                str(self.db_path),
                check_same_thread=False,
                isolation_level=None,
            )
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA journal_mode = WAL;")
            conn.execute("PRAGMA synchronous = NORMAL;")
            conn.execute("PRAGMA busy_timeout = 5000;")
            conn.execute("PRAGMA foreign_keys = ON;")
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS snapshots (
                    id TEXT PRIMARY KEY,
                    created_at TEXT NOT NULL,
                    source_mode TEXT NOT NULL,
                    packs_ok INTEGER NOT NULL,
                    packs_failed INTEGER NOT NULL,
                    divergence_count INTEGER NOT NULL DEFAULT 0,
                    top_spread_pp REAL,
                    top_funding_coin TEXT,
                    top_funding_apr REAL,
                    best_morpho_vault TEXT,
                    best_morpho_apy REAL,
                    fx_eur REAL,
                    fx_jpy REAL,
                    payload_json TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_snapshots_created_at
                    ON snapshots(created_at DESC);

                CREATE TABLE IF NOT EXISTS briefs (
                    id TEXT PRIMARY KEY,
                    created_at TEXT NOT NULL,
                    completed_at TEXT,
                    question TEXT NOT NULL,
                    status TEXT NOT NULL,
                    include_quant_sandbox INTEGER NOT NULL DEFAULT 1,
                    model TEXT NOT NULL,
                    answer_markdown TEXT NOT NULL DEFAULT '',
                    quant_code TEXT NOT NULL DEFAULT '',
                    quant_stdout TEXT NOT NULL DEFAULT '',
                    quant_stderr TEXT NOT NULL DEFAULT '',
                    chart_svg TEXT NOT NULL DEFAULT '',
                    pack_calls_json TEXT NOT NULL DEFAULT '[]',
                    metrics_json TEXT NOT NULL DEFAULT '{}',
                    error TEXT
                );
                CREATE INDEX IF NOT EXISTS idx_briefs_created_at
                    ON briefs(created_at DESC);

                CREATE TABLE IF NOT EXISTS brief_events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    brief_id TEXT NOT NULL REFERENCES briefs(id) ON DELETE CASCADE,
                    seq INTEGER NOT NULL,
                    created_at TEXT NOT NULL,
                    event_type TEXT NOT NULL,
                    payload_json TEXT NOT NULL,
                    UNIQUE(brief_id, seq)
                );
                CREATE INDEX IF NOT EXISTS idx_brief_events_brief_seq
                    ON brief_events(brief_id, seq ASC);
                """
            )
            self._conn = conn
            self.recover_interrupted_briefs()

    def recover_interrupted_briefs(self) -> int:
        """Mark leftover queued/running briefs from a crashed process as failed on startup."""
        now = utc_now_iso()
        reason = "Interrupted by server restart"
        with self._lock:
            conn = self._require_conn()
            rows = conn.execute(
                "SELECT id FROM briefs WHERE status IN ('queued', 'running')"
            ).fetchall()
            if not rows:
                return 0
            conn.execute(
                """
                UPDATE briefs
                SET status = 'failed',
                    completed_at = COALESCE(completed_at, ?),
                    error = ?
                WHERE status IN ('queued', 'running')
                """,
                (now, reason),
            )
            for row in rows:
                self.append_brief_event(row["id"], "error", {"message": reason})
            return len(rows)

    def _require_conn(self) -> sqlite3.Connection:
        if self._conn is None:
            raise RuntimeError("MarketStore is not initialized")
        return self._conn

    def close(self) -> None:
        with self._lock:
            if self._conn is not None:
                try:
                    self._conn.execute("PRAGMA wal_checkpoint(PASSIVE);")
                except sqlite3.Error:
                    pass
                self._conn.close()
                self._conn = None

    def health_check(self) -> bool:
        with self._lock:
            conn = self._require_conn()
            row = conn.execute("SELECT 1 AS ok").fetchone()
            return bool(row and row["ok"] == 1)

    def save_snapshot(self, snapshot: dict[str, Any]) -> dict[str, Any]:
        snap_id = snapshot.get("id") or f"snap_{uuid.uuid4().hex[:12]}"
        created_at = snapshot.get("created_at") or utc_now_iso()
        snapshot["id"] = snap_id
        snapshot["created_at"] = created_at

        summary = snapshot.get("summary") or {}
        fx_rates = (snapshot.get("fx") or {}).get("rates") or {}
        payload_json = json.dumps(snapshot, separators=(",", ":"))

        with self._lock:
            conn = self._require_conn()
            conn.execute(
                """
                INSERT INTO snapshots (
                    id, created_at, source_mode, packs_ok, packs_failed,
                    divergence_count, top_spread_pp, top_funding_coin, top_funding_apr,
                    best_morpho_vault, best_morpho_apy, fx_eur, fx_jpy, payload_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    snap_id,
                    created_at,
                    str(snapshot.get("source_mode") or "live"),
                    int(summary.get("packs_ok") or 0),
                    int(summary.get("packs_failed") or 0),
                    int(summary.get("divergence_count") or 0),
                    summary.get("top_spread_pp"),
                    summary.get("top_funding_coin"),
                    summary.get("top_funding_apr"),
                    summary.get("best_morpho_vault"),
                    summary.get("best_morpho_apy"),
                    fx_rates.get("EUR"),
                    fx_rates.get("JPY"),
                    payload_json,
                ),
            )
        return snapshot

    def list_snapshots(self, limit: int = 30) -> list[dict[str, Any]]:
        with self._lock:
            conn = self._require_conn()
            rows = conn.execute(
                """
                SELECT id, created_at, source_mode, packs_ok, packs_failed,
                       divergence_count, top_spread_pp, top_funding_coin, top_funding_apr,
                       best_morpho_vault, best_morpho_apy, fx_eur, fx_jpy
                FROM snapshots
                ORDER BY created_at DESC, rowid DESC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()
        items = [dict(r) for r in rows]
        for idx, item in enumerate(items):
            if idx + 1 < len(items):
                prev = items[idx + 1]
                item["delta_spread_pp"] = _diff(item.get("top_spread_pp"), prev.get("top_spread_pp"))
                item["delta_funding_apr"] = _diff(item.get("top_funding_apr"), prev.get("top_funding_apr"))
                item["delta_morpho_apy"] = _diff(item.get("best_morpho_apy"), prev.get("best_morpho_apy"))
            else:
                item["delta_spread_pp"] = None
                item["delta_funding_apr"] = None
                item["delta_morpho_apy"] = None
        return items

    def get_latest_snapshot(self) -> dict[str, Any] | None:
        with self._lock:
            conn = self._require_conn()
            row = conn.execute(
                "SELECT payload_json FROM snapshots ORDER BY created_at DESC, rowid DESC LIMIT 1"
            ).fetchone()
        if not row:
            return None
        return json.loads(row["payload_json"])

    def get_snapshot(self, snapshot_id: str) -> dict[str, Any] | None:
        with self._lock:
            conn = self._require_conn()
            row = conn.execute(
                "SELECT payload_json FROM snapshots WHERE id = ?",
                (snapshot_id,),
            ).fetchone()
        if not row:
            return None
        return json.loads(row["payload_json"])

    def get_drift_series(self, limit: int = 24) -> list[dict[str, Any]]:
        with self._lock:
            conn = self._require_conn()
            rows = conn.execute(
                """
                SELECT id, created_at, top_spread_pp, top_funding_coin, top_funding_apr,
                       best_morpho_apy, fx_eur, fx_jpy
                FROM snapshots
                ORDER BY created_at DESC, rowid DESC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()
        return [dict(r) for r in reversed(rows)]

    def create_brief(
        self,
        *,
        question: str,
        include_quant_sandbox: bool,
        model: str,
    ) -> dict[str, Any]:
        brief_id = f"brief_{uuid.uuid4().hex[:12]}"
        created_at = utc_now_iso()
        with self._lock:
            conn = self._require_conn()
            conn.execute(
                """
                INSERT INTO briefs (
                    id, created_at, question, status, include_quant_sandbox, model
                ) VALUES (?, ?, ?, 'running', ?, ?)
                """,
                (brief_id, created_at, question, 1 if include_quant_sandbox else 0, model),
            )
        return {
            "id": brief_id,
            "created_at": created_at,
            "completed_at": None,
            "question": question,
            "status": "running",
            "include_quant_sandbox": include_quant_sandbox,
            "model": model,
            "answer_markdown": "",
            "quant_code": "",
            "quant_stdout": "",
            "quant_stderr": "",
            "chart_svg": "",
            "pack_calls": [],
            "metrics": {},
            "error": None,
        }

    def append_brief_event(
        self,
        brief_id: str,
        event_type: str,
        payload: dict[str, Any],
    ) -> dict[str, Any]:
        created_at = utc_now_iso()
        payload_json = json.dumps(payload, separators=(",", ":"))
        with self._lock:
            conn = self._require_conn()
            row = conn.execute(
                "SELECT COALESCE(MAX(seq), 0) AS max_seq FROM brief_events WHERE brief_id = ?",
                (brief_id,),
            ).fetchone()
            seq = int(row["max_seq"]) + 1 if row else 1
            conn.execute(
                """
                INSERT INTO brief_events (brief_id, seq, created_at, event_type, payload_json)
                VALUES (?, ?, ?, ?, ?)
                """,
                (brief_id, seq, created_at, event_type, payload_json),
            )
        return {
            "seq": seq,
            "created_at": created_at,
            "event_type": event_type,
            "payload": payload,
        }

    def update_brief(
        self,
        brief_id: str,
        *,
        status: str | None = None,
        completed: bool = False,
        answer_markdown: str | None = None,
        quant_code: str | None = None,
        quant_stdout: str | None = None,
        quant_stderr: str | None = None,
        chart_svg: str | None = None,
        pack_calls: list[dict[str, Any]] | None = None,
        metrics: dict[str, Any] | None = None,
        error: str | None = None,
    ) -> None:
        fields: list[str] = []
        values: list[Any] = []
        if status is not None:
            fields.append("status = ?")
            values.append(status)
        if completed:
            fields.append("completed_at = ?")
            values.append(utc_now_iso())
        if answer_markdown is not None:
            fields.append("answer_markdown = ?")
            values.append(answer_markdown)
        if quant_code is not None:
            fields.append("quant_code = ?")
            values.append(quant_code)
        if quant_stdout is not None:
            fields.append("quant_stdout = ?")
            values.append(quant_stdout)
        if quant_stderr is not None:
            fields.append("quant_stderr = ?")
            values.append(quant_stderr)
        if chart_svg is not None:
            fields.append("chart_svg = ?")
            values.append(chart_svg)
        if pack_calls is not None:
            fields.append("pack_calls_json = ?")
            values.append(json.dumps(pack_calls, separators=(",", ":")))
        if metrics is not None:
            fields.append("metrics_json = ?")
            values.append(json.dumps(metrics, separators=(",", ":")))
        if error is not None:
            fields.append("error = ?")
            values.append(error)
        if not fields:
            return
        values.append(brief_id)
        with self._lock:
            conn = self._require_conn()
            conn.execute(f"UPDATE briefs SET {', '.join(fields)} WHERE id = ?", values)

    def get_brief_events(self, brief_id: str, after_seq: int = 0) -> list[dict[str, Any]]:
        with self._lock:
            conn = self._require_conn()
            rows = conn.execute(
                """
                SELECT seq, created_at, event_type, payload_json
                FROM brief_events
                WHERE brief_id = ? AND seq > ?
                ORDER BY seq ASC
                """,
                (brief_id, after_seq),
            ).fetchall()
        return [
            {
                "seq": int(r["seq"]),
                "created_at": r["created_at"],
                "event_type": r["event_type"],
                "payload": json.loads(r["payload_json"]),
            }
            for r in rows
        ]

    def get_brief(self, brief_id: str) -> dict[str, Any] | None:
        with self._lock:
            conn = self._require_conn()
            row = conn.execute("SELECT * FROM briefs WHERE id = ?", (brief_id,)).fetchone()
        if not row:
            return None
        return _row_to_brief(row, include_events=self.get_brief_events(brief_id))

    def list_briefs(self, limit: int = 30) -> list[dict[str, Any]]:
        with self._lock:
            conn = self._require_conn()
            rows = conn.execute(
                """
                SELECT id, created_at, completed_at, question, status,
                       include_quant_sandbox, model, error, metrics_json
                FROM briefs
                ORDER BY created_at DESC, rowid DESC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()
        out: list[dict[str, Any]] = []
        for r in rows:
            out.append(
                {
                    "id": r["id"],
                    "created_at": r["created_at"],
                    "completed_at": r["completed_at"],
                    "question": r["question"],
                    "status": r["status"],
                    "include_quant_sandbox": bool(r["include_quant_sandbox"]),
                    "model": r["model"],
                    "error": r["error"],
                    "metrics": json.loads(r["metrics_json"] or "{}"),
                }
            )
        return out


def _diff(current: float | None, previous: float | None) -> float | None:
    if current is None or previous is None:
        return None
    return round(float(current) - float(previous), 3)


def _row_to_brief(row: sqlite3.Row, *, include_events: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    return {
        "id": row["id"],
        "created_at": row["created_at"],
        "completed_at": row["completed_at"],
        "question": row["question"],
        "status": row["status"],
        "include_quant_sandbox": bool(row["include_quant_sandbox"]),
        "model": row["model"],
        "answer_markdown": row["answer_markdown"],
        "quant_code": row["quant_code"],
        "quant_stdout": row["quant_stdout"],
        "quant_stderr": row["quant_stderr"],
        "chart_svg": row["chart_svg"],
        "pack_calls": json.loads(row["pack_calls_json"] or "[]"),
        "metrics": json.loads(row["metrics_json"] or "{}"),
        "error": row["error"],
        "events": include_events if include_events is not None else [],
    }
