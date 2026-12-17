"""归档库只读查询，供 /api/archive 接口使用。"""

import json
import logging
import sqlite3
from datetime import datetime, timedelta

from ..patrol.util import BEIJING, iso_to_ts, ts_to_iso
from . import db

logger = logging.getLogger(__name__)

COUNT_NOTE = "按巡检间隔/日志窗口折算的估算值"

ALERT_COLUMNS = (
    "signature",
    "kind",
    "service",
    "title",
    "severity",
    "severity_max",
    "status",
    "ai_category",
    "ai_reason",
    "actionable",
    "first_seen",
    "last_seen",
    "total_count_est",
    "days_seen",
    "latest_incident_id",
    "incident_ids",
    "case_ids",
    "updated_at",
)

DAILY_COLUMNS = (
    "signature",
    "day",
    "count_est",
    "rounds",
    "severity_max",
    "first_seen",
    "last_seen",
)

SAMPLE_COLUMNS = (
    "id",
    "signature",
    "kind",
    "content",
    "content_hash",
    "log_time",
    "trace_id",
    "thread",
    "logger",
    "stack",
    "first_seen",
    "last_seen",
    "hits",
    "created_at",
)


def time_param(value, end_of_day=False):
    """把接口传入的 ISO 时间或日期统一成 +08:00 的 ISO 文本；无法解析返回 None。"""
    text = (value or "").strip()
    if not text:
        return None
    ts = iso_to_ts(text)
    if not ts:
        return None
    if end_of_day and len(text) == 10:
        ts += 86399.999
    return ts_to_iso(ts)


def _like_pattern(text):
    escaped = text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return "%" + escaped + "%"


def _round_est(value):
    try:
        return int(round(float(value or 0)))
    except (TypeError, ValueError):
        return 0


def _json_list(value):
    if isinstance(value, list):
        return value
    try:
        parsed = json.loads(value or "[]")
    except Exception:  # noqa: BLE001
        return []
    return parsed if isinstance(parsed, list) else []


def _alert_dict(row, include_raw=False):
    item = {key: row[key] for key in ALERT_COLUMNS}
    item["actionable"] = bool(item["actionable"]) if item["actionable"] is not None else None
    item["total_count_est"] = _round_est(item["total_count_est"])
    item["days_seen"] = int(item["days_seen"] or 0)
    item["incident_ids"] = _json_list(item["incident_ids"])
    item["case_ids"] = _json_list(item["case_ids"])
    if include_raw:
        item["raw_json"] = row["raw_json"]
    return item


def _recent_days(days=7):
    today = datetime.now(BEIJING).date()
    return [
        (today - timedelta(days=offset)).strftime("%Y-%m-%d")
        for offset in range(days - 1, -1, -1)
    ]


def _daily_entries(rows):
    return [
        {
            "day": row["day"],
            "count_est": _round_est(row["count_est"]),
            "rounds": int(row["rounds"] or 0),
            "severity_max": row["severity_max"],
            "first_seen": row["first_seen"],
            "last_seen": row["last_seen"],
        }
        for row in rows
    ]


def empty_list(limit=50, offset=0):
    return {
        "total": 0,
        "limit": limit,
        "offset": offset,
        "items": [],
        "count_note": COUNT_NOTE,
    }


def list_alerts(from_text=None, to_text=None, service=None, severity=None, q=None,
                limit=50, offset=0):
    conn = db.read_conn()
    if conn is None:
        return empty_list(limit, offset)
    try:
        where = []
        params = []
        if from_text:
            where.append("last_seen >= ?")
            params.append(from_text)
        if to_text:
            where.append("last_seen <= ?")
            params.append(to_text)
        if service:
            where.append("service = ?")
            params.append(service)
        if severity:
            where.append("severity = ?")
            params.append(severity)
        if q:
            pattern = _like_pattern(q)
            where.append(
                "(title LIKE ? ESCAPE '\\' OR ai_reason LIKE ? ESCAPE '\\' "
                "OR signature LIKE ? ESCAPE '\\')"
            )
            params.extend([pattern, pattern, pattern])
        clause = (" WHERE " + " AND ".join(where)) if where else ""
        total = conn.execute("SELECT COUNT(*) FROM alerts" + clause, params).fetchone()[0]
        rows = conn.execute(
            "SELECT %s FROM alerts%s ORDER BY last_seen DESC, signature DESC LIMIT ? OFFSET ?"
            % (", ".join(ALERT_COLUMNS), clause),
            params + [limit, offset],
        ).fetchall()

        days = _recent_days(7)
        daily_map = {}
        signatures = [row["signature"] for row in rows]
        if signatures:
            placeholders = ",".join("?" for _ in signatures)
            for item in conn.execute(
                "SELECT %s FROM alert_daily WHERE signature IN (%s) AND day >= ? AND day <= ?"
                % (", ".join(DAILY_COLUMNS), placeholders),
                signatures + [days[0], days[-1]],
            ):
                daily_map.setdefault(item["signature"], {})[item["day"]] = item

        items = []
        for row in rows:
            item = _alert_dict(row)
            by_day = daily_map.get(row["signature"]) or {}
            item["daily"] = [
                {
                    "day": day,
                    "count_est": _round_est(by_day[day]["count_est"]) if day in by_day else 0,
                    "rounds": int(by_day[day]["rounds"] or 0) if day in by_day else 0,
                }
                for day in days
            ]
            items.append(item)
        return {
            "total": int(total or 0),
            "limit": limit,
            "offset": offset,
            "items": items,
            "count_note": COUNT_NOTE,
        }
    finally:
        conn.close()


def get_alert(signature):
    conn = db.read_conn()
    if conn is None:
        return None
    try:
        row = conn.execute(
            "SELECT * FROM alerts WHERE signature = ?", (signature,)
        ).fetchone()
        if row is None:
            return None
        alert = _alert_dict(row, include_raw=True)
        daily = _daily_entries(
            conn.execute(
                "SELECT %s FROM alert_daily WHERE signature = ? ORDER BY day ASC"
                % ", ".join(DAILY_COLUMNS),
                (signature,),
            ).fetchall()
        )
        samples = []
        for item in conn.execute(
            "SELECT %s FROM samples WHERE signature = ? ORDER BY first_seen ASC, id ASC"
            % ", ".join(SAMPLE_COLUMNS),
            (signature,),
        ):
            entry = {key: item[key] for key in item.keys()}
            entry["hits"] = int(entry.get("hits") or 0)
            if entry.get("kind") == "rows":
                try:
                    entry["rows"] = json.loads(entry.get("content") or "")
                except Exception:  # noqa: BLE001
                    pass
            samples.append(entry)
        return {
            "alert": alert,
            "alert_daily": daily,
            "samples": samples,
            "count_note": COUNT_NOTE,
        }
    finally:
        conn.close()


def _table_count(conn, table):
    return int(conn.execute("SELECT COUNT(*) FROM %s" % table).fetchone()[0] or 0)


def _min_max(conn, table, column):
    row = conn.execute(
        "SELECT MIN(%s), MAX(%s) FROM %s" % (column, column, table)
    ).fetchone()
    return (row[0], row[1]) if row else (None, None)


def empty_stats():
    path = db.database_path()
    return {
        "runs": 0,
        "alerts": 0,
        "alert_daily": 0,
        "alert_round_seen": 0,
        "samples": 0,
        "cases": 0,
        "runs_from": None,
        "runs_to": None,
        "alerts_from": None,
        "alerts_to": None,
        "alert_daily_from": None,
        "alert_daily_to": None,
        "samples_from": None,
        "samples_to": None,
        "cases_from": None,
        "cases_to": None,
        "db_path": str(path),
        "db_bytes": 0,
        "schema_version": None,
        "count_note": COUNT_NOTE,
    }


def stats():
    path = db.database_path()
    data = empty_stats()
    if path.exists():
        try:
            data["db_bytes"] = int(path.stat().st_size)
        except OSError:
            pass
    conn = db.read_conn()
    if conn is None:
        return data
    try:
        for table in ("runs", "alerts", "alert_daily", "alert_round_seen", "samples", "cases"):
            data[table] = _table_count(conn, table)
        data["runs_from"], data["runs_to"] = _min_max(conn, "runs", "t")
        data["alerts_from"] = conn.execute("SELECT MIN(first_seen) FROM alerts").fetchone()[0]
        data["alerts_to"] = conn.execute("SELECT MAX(last_seen) FROM alerts").fetchone()[0]
        data["alert_daily_from"], data["alert_daily_to"] = _min_max(
            conn, "alert_daily", "day"
        )
        data["samples_from"] = conn.execute("SELECT MIN(first_seen) FROM samples").fetchone()[0]
        data["samples_to"] = conn.execute("SELECT MAX(last_seen) FROM samples").fetchone()[0]
        data["cases_from"], data["cases_to"] = _min_max(conn, "cases", "created_at")
        row = conn.execute(
            "SELECT version FROM schema_version ORDER BY version DESC LIMIT 1"
        ).fetchone()
        if row:
            data["schema_version"] = row[0]
    except sqlite3.Error as exc:
        logger.warning("归档库统计失败：%s", exc)
    finally:
        conn.close()
    return data
