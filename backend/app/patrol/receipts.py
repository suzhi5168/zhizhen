"""Persist each patrol execution so a missing or partial run stays visible."""

from __future__ import annotations

import json
import uuid

from ..archive import db
from .util import now_iso


def _json(value):
    return json.dumps(value or {}, ensure_ascii=False, default=str)


def begin(mode):
    run_id = "pr-" + uuid.uuid4().hex[:16]
    started = now_iso()
    try:
        with db.write_conn() as conn:
            conn.execute(_INTERRUPT_SQL, (started, "service_restart"))
            conn.execute(
                "INSERT INTO patrol_executions (id, mode, status, started_at) VALUES (?, ?, 'running', ?)",
                (run_id, str(mode or "all"), started),
            )
    except Exception:
        return "", started
    return run_id, started


_INTERRUPT_SQL = (
    "UPDATE patrol_executions SET status = 'error', ended_at = COALESCE(ended_at, ?), "
    "error_message = CASE WHEN error_message = '' THEN ? ELSE error_message END "
    "WHERE status = 'running'"
)


def interrupt_running(reason="service_restart"):
    try:
        with db.write_conn() as conn:
            conn.execute(_INTERRUPT_SQL, (now_iso(), str(reason or "service_restart")))
    except Exception:
        pass


def finish(run_id, status, summary=None, error=""):
    if not run_id:
        return
    try:
        with db.write_conn() as conn:
            conn.execute(
                "UPDATE patrol_executions SET status = ?, ended_at = ?, summary_json = ?, error_message = ? WHERE id = ?",
                (status, now_iso(), _json(summary), str(error or "")[:500], run_id),
            )
    except Exception:
        pass


def latest(limit=10):
    conn = db.read_conn()
    if conn is None:
        return []
    try:
        rows = conn.execute(
            "SELECT id, mode, status, started_at, ended_at, summary_json, error_message "
            "FROM patrol_executions ORDER BY started_at DESC, id DESC LIMIT ?",
            (max(1, min(int(limit or 10), 100)),),
        ).fetchall()
        result = []
        for row in rows:
            item = dict(row)
            try:
                item["summary"] = json.loads(item.pop("summary_json") or "{}")
            except ValueError:
                item["summary"] = {}
            result.append(item)
        return result
    except Exception:
        return []
    finally:
        conn.close()
