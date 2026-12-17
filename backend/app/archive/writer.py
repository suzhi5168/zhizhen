"""归档写入：巡检轮次快照、按签名归并的告警、每日估算次数、样本与案卷索引。

调用方负责兜底异常：巡检和案卷保存都不能因为归档失败而失败。
"""

import hashlib
import json
import re
import time
from datetime import datetime, timedelta

from ..config import settings
from ..patrol.util import BEIJING, iso_to_ts, now_iso
from . import db

SAMPLE_KEEP_LATEST = 20
DEFAULT_LOG_WINDOW_MIN = 30.0
ROUND_SEEN_KEEP_DAYS = 2
SEVERITY_RANK = {"忽略": 0, "一般": 1, "严重": 2, "紧急": 3}


def _text(value):
    if value is None:
        return None
    if isinstance(value, str):
        return value
    return str(value)


def _as_int(value, default=0):
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _as_float(value, default=0.0):
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _as_flag(value):
    if value is None:
        return None
    return 1 if value else 0


def _json_text(value, default="{}"):
    try:
        return json.dumps(value, ensure_ascii=False, default=str)
    except Exception:  # noqa: BLE001
        return default


def _json_list(value):
    if isinstance(value, list):
        return value
    try:
        parsed = json.loads(value or "[]")
    except Exception:  # noqa: BLE001
        return []
    return parsed if isinstance(parsed, list) else []


def _append_unique(items, value):
    if value is None:
        return items
    text = _text(value)
    if not text or text in items:
        return items
    return items + [text]


def incident_key(incident):
    incident_id = _text(incident.get("id")) or ""
    if incident_id:
        return incident_id
    return "sig:%s" % (_text(incident.get("signature")) or "")


def _signature(incident):
    return _text(incident.get("signature")) or ""


def _incident_kind(incident):
    if incident.get("kind") == "rule":
        return "rule"
    if (_text(incident.get("signature")) or "").startswith("rule:"):
        return "rule"
    return "log"


def parse_window_minutes(value, default=DEFAULT_LOG_WINDOW_MIN):
    """把 30m / 1h / 4h15m / 1d2h / 90min / 30 这类写法解析成分钟数。"""
    text = _text(value) or ""
    text = text.strip().lower()
    if not text:
        return default
    # 先支持复合格式如 4h15m / 1d2h30m
    parts = re.findall(r"(\d+(?:\.\d+)?)\s*(days?|d|hours?|hrs?|hr|h|minutes?|mins?|min|m)", text)
    if parts:
        consumed = re.sub(
            r"(\d+(?:\.\d+)?)\s*(days?|d|hours?|hrs?|hr|h|minutes?|mins?|min|m)",
            "",
            text,
        ).strip()
        if not consumed:
            total = 0.0
            for num_str, unit in parts:
                num = float(num_str)
                if unit.startswith("d"):
                    total += num * 1440.0
                elif unit.startswith("h"):
                    total += num * 60.0
                else:
                    total += num
            return max(1.0, total)
    # 兜底纯数字（按分钟计）
    if re.fullmatch(r"\d+(?:\.\d+)?", text):
        return max(1.0, float(text))
    return default


def log_ratio():
    """日志类告警每轮折算比例：巡检间隔 / 日志窗口，最大取 1。"""
    try:
        interval = max(1, int(settings.patrol_interval_min or 10))
    except Exception:  # noqa: BLE001
        interval = 10
    window = parse_window_minutes(settings.patrol_log_window)
    return min(1.0, float(interval) / window)


def day_of(value):
    """按东八区把轮次时间归到 YYYY-MM-DD。"""
    ts = iso_to_ts(value)
    if not ts:
        ts = time.time()
    return datetime.fromtimestamp(ts, BEIJING).strftime("%Y-%m-%d")


def _earlier(left, right):
    if not left:
        return right
    if not right:
        return left
    return left if iso_to_ts(left) <= iso_to_ts(right) else right


def _later(left, right):
    if not left:
        return right
    if not right:
        return left
    return left if iso_to_ts(left) >= iso_to_ts(right) else right


def _severity_max(current, value):
    if not value:
        return current
    if not current:
        return value
    return value if SEVERITY_RANK.get(value, -1) >= SEVERITY_RANK.get(current, -1) else current


def _pick(new, old, latest):
    """最近一次 incident 的字段优先；为空时保留旧值。"""
    if latest and new not in (None, ""):
        return new
    if old not in (None, ""):
        return old
    return new


def _content_hash(content):
    return hashlib.sha1(content.encode("utf-8")).hexdigest()


def _raw_content_hash(message, stack):
    """raw 样本按 message + stack 去重，和轮次、traceId 等元数据无关。"""
    return _content_hash((message or "") + "\n" + (stack or ""))


def _signal_count(conn, signature):
    return int(
        conn.execute(
            "SELECT COUNT(*) FROM alert_daily WHERE signature = ?", (signature,)
        ).fetchone()[0]
        or 0
    )


def _upsert_alert(conn, incident, delta=0.0, day=None, update_meta=True):
    """按 signature upsert 告警；delta 是本轮新增的估算次数。

    update_meta=False 时只累加 total_count_est / days_seen，不用这条记录
    覆盖最近一次 incident 的展示字段（回填历史计数时使用）。
    """
    signature = _signature(incident)
    if not signature:
        return
    now = now_iso()
    incident_id = _text(incident.get("id"))
    case_id = _text(incident.get("case_id"))
    incident_last = _text(incident.get("last_seen"))
    incident_ts = iso_to_ts(incident_last)
    row = conn.execute("SELECT * FROM alerts WHERE signature = ?", (signature,)).fetchone()

    if row is None:
        conn.execute(
            """
            INSERT INTO alerts (
                signature, kind, service, title, severity, severity_max, status,
                ai_category, ai_reason, actionable, first_seen, last_seen,
                total_count_est, days_seen, latest_incident_id, incident_ids,
                case_ids, updated_at, raw_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                signature,
                _incident_kind(incident),
                _text(incident.get("service")),
                _text(incident.get("title")),
                _text(incident.get("severity")),
                _text(incident.get("severity")),
                _text(incident.get("status")),
                _text(incident.get("ai_category")),
                _text(incident.get("ai_reason")),
                _as_flag(incident.get("actionable")),
                _text(incident.get("first_seen")),
                incident_last,
                max(0.0, float(delta or 0)),
                _signal_count(conn, signature) if day else 0,
                incident_id,
                _json_text([incident_id] if incident_id else [], "[]"),
                _json_text([case_id] if case_id else [], "[]"),
                now,
                _json_text(incident) if incident_id else None,
            ),
        )
        return

    if not update_meta:
        total = _as_float(row["total_count_est"]) + float(delta or 0)
        days_seen = _signal_count(conn, signature) if day else int(row["days_seen"] or 0)
        conn.execute(
            """
            UPDATE alerts SET total_count_est = ?, days_seen = ?,
                first_seen = ?, last_seen = ?, updated_at = ?
            WHERE signature = ?
            """,
            (
                total,
                days_seen,
                _earlier(row["first_seen"], _text(incident.get("first_seen"))),
                _later(row["last_seen"], incident_last),
                now,
                signature,
            ),
        )
        return

    latest = incident_ts >= iso_to_ts(row["last_seen"])
    old_incident_ids = _json_list(row["incident_ids"])
    old_case_ids = _json_list(row["case_ids"])
    incident_ids = _append_unique(old_incident_ids, incident_id)
    case_ids = _append_unique(old_case_ids, case_id)
    total = _as_float(row["total_count_est"]) + float(delta or 0)
    days_seen = int(row["days_seen"] or 0)
    if day:
        days_seen = _signal_count(conn, signature)
    conn.execute(
        """
        UPDATE alerts SET
            kind = ?, service = ?, title = ?, severity = ?, severity_max = ?,
            status = ?, ai_category = ?, ai_reason = ?, actionable = ?,
            first_seen = ?, last_seen = ?, total_count_est = ?, days_seen = ?,
            latest_incident_id = ?, incident_ids = ?, case_ids = ?,
            updated_at = ?, raw_json = ?
        WHERE signature = ?
        """,
        (
            _incident_kind(incident),
            _pick(_text(incident.get("service")), row["service"], latest),
            _pick(_text(incident.get("title")), row["title"], latest),
            _pick(_text(incident.get("severity")), row["severity"], latest),
            _severity_max(row["severity_max"], _text(incident.get("severity"))),
            _pick(_text(incident.get("status")), row["status"], latest),
            _pick(_text(incident.get("ai_category")), row["ai_category"], latest),
            _pick(_text(incident.get("ai_reason")), row["ai_reason"], latest),
            _as_flag(incident.get("actionable"))
            if latest and incident.get("actionable") is not None
            else row["actionable"],
            _earlier(row["first_seen"], _text(incident.get("first_seen"))),
            _later(row["last_seen"], incident_last),
            total,
            days_seen,
            incident_id if latest and incident_id else row["latest_incident_id"],
            _json_text(incident_ids, "[]"),
            _json_text(case_ids, "[]"),
            now,
            _json_text(incident) if latest and incident_id else row["raw_json"],
            signature,
        ),
    )


def _accumulate_daily(conn, incident, round_t):
    """把一轮计入当天；返回 (本次增量, 日期)。规则类是当天最大值，不累加。"""
    signature = _signature(incident)
    count = _as_int(incident.get("count"))
    if not signature or count <= 0:
        return 0.0, None
    day = day_of(round_t)
    row = conn.execute(
        "SELECT * FROM alert_daily WHERE signature = ? AND day = ?", (signature, day)
    ).fetchone()
    current = _as_float(row["count_est"]) if row else 0.0
    if _incident_kind(incident) == "rule":
        new_value = max(current, float(count))
        delta = new_value - current
    else:
        delta = float(count) * log_ratio()
        new_value = current + delta
    rounds = (int(row["rounds"] or 0) if row else 0) + 1
    severity = _severity_max(row["severity_max"] if row else None, incident.get("severity"))
    first_seen = _earlier(row["first_seen"] if row else None, round_t) or round_t
    last_seen = _later(row["last_seen"] if row else None, round_t) or round_t
    conn.execute(
        """
        INSERT INTO alert_daily (
            signature, day, count_est, rounds, severity_max, first_seen, last_seen
        ) VALUES (?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(signature, day) DO UPDATE SET
            count_est = excluded.count_est,
            rounds = excluded.rounds,
            severity_max = excluded.severity_max,
            first_seen = excluded.first_seen,
            last_seen = excluded.last_seen
        """,
        (signature, day, new_value, rounds, severity, first_seen, last_seen),
    )
    return delta, day


def _upsert_sample(conn, signature, kind, content, content_hash, round_t,
                   bump_hits=True, log_time=None, trace_id=None, thread=None,
                   logger=None, stack=None, allow_empty=False):
    if not content and not allow_empty:
        return
    now = now_iso()
    if bump_hits:
        conn.execute(
            """
            INSERT INTO samples (
                signature, kind, content, content_hash, log_time, trace_id, thread,
                logger, stack, first_seen, last_seen, hits, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?)
            ON CONFLICT(signature, kind, content_hash) DO UPDATE SET
                hits = samples.hits + 1,
                last_seen = excluded.last_seen
            """,
            (
                signature, kind, content, content_hash, log_time, trace_id, thread,
                logger, stack, round_t, round_t, now,
            ),
        )
    else:
        conn.execute(
            """
            INSERT OR IGNORE INTO samples (
                signature, kind, content, content_hash, log_time, trace_id, thread,
                logger, stack, first_seen, last_seen, hits, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?)
            """,
            (
                signature, kind, content, content_hash, log_time, trace_id, thread,
                logger, stack, round_t, round_t, now,
            ),
        )


def _prune_samples(conn, signature, kind, keep=SAMPLE_KEEP_LATEST):
    """每个 signature 每种 kind 保留最早 1 条 + 最近 keep 条。"""
    conn.execute(
        """
        DELETE FROM samples
        WHERE signature = ? AND kind = ?
          AND id NOT IN (
              SELECT id FROM (
                  SELECT id FROM samples
                  WHERE signature = ? AND kind = ?
                  ORDER BY id ASC LIMIT 1
              )
              UNION
              SELECT id FROM (
                  SELECT id FROM samples
                  WHERE signature = ? AND kind = ?
                  ORDER BY id DESC LIMIT ?
              )
          )
        """,
        (signature, kind, signature, kind, signature, kind, keep),
    )


def _sample_entries(incident):
    """返回 [(kind, content)]；规则类告警的 sample 本身是规则返回行。"""
    entries = []
    sample = incident.get("sample")
    if isinstance(sample, str) and sample.strip():
        kind = "rows" if _incident_kind(incident) == "rule" else "log"
        entries.append((kind, sample))
    rows = incident.get("rows")
    if isinstance(rows, list) and rows:
        entries.append(("rows", _json_text(rows, "[]")))
    return entries


def _insert_samples(conn, incident, round_t, bump_hits=True):
    signature = _signature(incident)
    if not signature:
        return
    for kind, content in _sample_entries(incident):
        _upsert_sample(
            conn, signature, kind, content, _content_hash(content), round_t,
            bump_hits=bump_hits,
        )
    for kind in ("log", "rows"):
        _prune_samples(conn, signature, kind)


def _insert_raw_samples(conn, signature, round_t, raw_samples, bump_hits=True):
    """写入 kind=raw 的完整日志样本；同内容按 content_hash 累加 hits。"""
    for item in raw_samples or []:
        if not isinstance(item, dict):
            continue
        message = _text(item.get("message")) or ""
        stack = _text(item.get("stack")) or ""
        if not message and not stack:
            continue
        _upsert_sample(
            conn,
            signature,
            "raw",
            message,
            _raw_content_hash(message, stack),
            round_t,
            bump_hits=bump_hits,
            log_time=_text(item.get("time")),
            trace_id=_text(item.get("trace_id")),
            thread=_text(item.get("thread")),
            logger=_text(item.get("logger")),
            stack=stack,
            allow_empty=True,
        )
    _prune_samples(conn, signature, "raw")


def _upsert_run(conn, run):
    notes = run.get("notes")
    conn.execute(
        """
        INSERT INTO runs (
            t, kinds, errors, signatures, severe, complete, notes, auto_cases,
            incidents, ai_checked, ai_downgraded, ai_upgraded, noise_downgraded,
            error, raw_json, archived_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(t, kinds) DO UPDATE SET
            errors=excluded.errors,
            signatures=excluded.signatures,
            severe=excluded.severe,
            complete=excluded.complete,
            notes=excluded.notes,
            auto_cases=excluded.auto_cases,
            incidents=excluded.incidents,
            ai_checked=excluded.ai_checked,
            ai_downgraded=excluded.ai_downgraded,
            ai_upgraded=excluded.ai_upgraded,
            noise_downgraded=excluded.noise_downgraded,
            error=excluded.error,
            raw_json=excluded.raw_json,
            archived_at=excluded.archived_at
        """,
        (
            _text(run.get("t")) or "",
            _text(run.get("kinds")) or "",
            _as_int(run.get("errors")),
            _as_int(run.get("signatures")),
            _as_int(run.get("severe")),
            _as_flag(bool(run.get("complete"))),
            _json_text(notes if isinstance(notes, list) else [], "[]"),
            _as_int(run.get("auto_cases")),
            _as_int(run.get("incidents")),
            _as_int(run.get("ai_checked")),
            _as_int(run.get("ai_downgraded")),
            _as_int(run.get("ai_upgraded")),
            _as_int(run.get("noise_downgraded")),
            _text(run.get("error")),
            _json_text(run),
            now_iso(),
        ),
    )


def _apply_round(conn, incident, round_t, raw_samples=None, check_seen=True,
                 bump_hits=True, update_meta=True):
    """把一轮归档：防重复、累加每日次数、更新告警、写样本。"""
    signature = _signature(incident)
    if not signature:
        return
    round_t = _text(round_t) or now_iso()
    day = day_of(round_t)
    cursor = conn.execute(
        """
        INSERT OR IGNORE INTO alert_round_seen (signature, round_t, day, recorded_at)
        VALUES (?, ?, ?, ?)
        """,
        (signature, round_t, day, now_iso()),
    )
    if check_seen and cursor.rowcount == 0:
        # 同一轮重复写：只刷新最近一次 incident 的展示字段，不再计次数、不再加样本 hits。
        _upsert_alert(conn, incident, update_meta=update_meta)
        return
    delta, counted_day = _accumulate_daily(conn, incident, round_t)
    _upsert_alert(
        conn, incident, delta=delta, day=counted_day, update_meta=update_meta
    )
    _insert_samples(conn, incident, round_t, bump_hits=bump_hits)
    _insert_raw_samples(conn, signature, round_t, raw_samples, bump_hits=bump_hits)


def _prune_round_seen(conn, keep_days=ROUND_SEEN_KEEP_DAYS):
    cutoff = (datetime.now(BEIJING) - timedelta(days=max(1, keep_days) - 1)).strftime(
        "%Y-%m-%d"
    )
    conn.execute("DELETE FROM alert_round_seen WHERE day < ?", (cutoff,))


def archive_patrol(runs, incidents, touched_incidents, round_t=None, raw_samples=None):
    """把一次 state.save() 的快照写进归档库，所有表在同一个事务里。

    touched_incidents 是本轮新产生的告警，按 signature 每轮只计一次。
    raw_samples 由 state 从内存侧通道传入：{incident_key: [完整样本]}，不落 JSON。
    """
    run_items = [item for item in (runs or []) if isinstance(item, dict)]
    incident_items = [item for item in (incidents or []) if isinstance(item, dict)]
    touched = {}
    for incident in touched_incidents or []:
        if isinstance(incident, dict):
            signature = _signature(incident)
            if signature:
                touched[signature] = incident
    if not run_items and not incident_items and not touched:
        return
    raw_map = raw_samples if isinstance(raw_samples, dict) else {}
    round_t = _text(round_t) or now_iso()
    with db.write_conn() as conn:
        for run in run_items:
            _upsert_run(conn, run)
        for incident in incident_items:
            _upsert_alert(conn, incident)
        for signature, incident in touched.items():
            entries = raw_map.get(incident_key(incident)) or raw_map.get(
                "sig:%s" % signature
            ) or []
            _apply_round(conn, incident, round_t, raw_samples=entries)
        _prune_round_seen(conn)


def _upsert_case(conn, data, updated_at=None, raw_text=None):
    if not isinstance(data, dict):
        return
    case_id = _text(data.get("id"))
    if not case_id:
        return
    raw_json = raw_text if raw_text is not None else _json_text(data)
    conn.execute(
        """
        INSERT INTO cases (
            id, status, source, module, created_at, question, conclusion,
            report_title, updated_at, series_id, episode_no, previous_case_id,
            current_run_id, current_diagnosis_id, raw_json
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(id) DO UPDATE SET
            status=excluded.status,
            source=excluded.source,
            module=excluded.module,
            created_at=excluded.created_at,
            question=excluded.question,
            conclusion=excluded.conclusion,
            report_title=excluded.report_title,
            updated_at=excluded.updated_at,
            series_id=excluded.series_id,
            episode_no=excluded.episode_no,
            previous_case_id=excluded.previous_case_id,
            current_run_id=excluded.current_run_id,
            current_diagnosis_id=excluded.current_diagnosis_id,
            raw_json=excluded.raw_json
        """,
        (
            case_id,
            _text(data.get("status")),
            _text(data.get("source")),
            _text(data.get("module")) or "auto_patrol",
            _text(data.get("created_at")),
            (_text(data.get("question")) or "")[:500],
            _text(data.get("conclusion")),
            _text(data.get("report_title")),
            updated_at or now_iso(),
            _text(data.get("series_id")),
            _as_int(data.get("episode_no"), 1),
            _text(data.get("previous_case_id")),
            _text(data.get("current_run_id")),
            _text(data.get("current_diagnosis_id")),
            raw_json,
        ),
    )


def archive_case(data):
    """案卷每保存一次就 upsert 一行索引，失败由调用方兜底。"""
    if not isinstance(data, dict) or not data.get("id"):
        return
    with db.write_conn() as conn:
        _upsert_case(conn, data)


def _signature_incident(signature, item, severity=None, count=0, last_seen=None):
    """把 signatures.json 的一条签名记录转成 incident 形状，供回填使用。"""
    item = item if isinstance(item, dict) else {}
    first_seen = _text(item.get("first_seen")) or _text(last_seen)
    return {
        "id": "",
        "kind": "rule" if signature.startswith("rule:") else "log",
        "title": _text(item.get("title")),
        "service": _text(item.get("service")),
        "signature": signature,
        "count": _as_int(count),
        "count_estimated": False,
        "sample_count": 0,
        "baseline": 1 if item.get("baseline") else 0,
        "severity": severity,
        "reasons": [],
        "status": "已静默" if item.get("muted") else "新问题",
        "sample": "",
        "rows": [],
        "first_seen": first_seen,
        "last_seen": _text(last_seen) or _text(item.get("last_seen")),
        "matched_record": item.get("matched_record"),
        "case_id": _text(item.get("case_id")),
        "notified": False,
        "action": None,
        "ai_category": None,
        "ai_reason": None,
        "actionable": None,
        "exception_class": _text(item.get("exception_class")),
        "muted": bool(item.get("muted")),
    }


def backfill(runs, incidents, cases, signatures=None):
    """导入历史数据；cases 为 [(dict, raw_text, updated_at)]。

    alerts / alert_daily 每次重跑前清空后重建（回填判重方式），runs / samples /
    cases 按主键或内容哈希幂等写入。
    """
    round_now = now_iso()
    incident_items = [item for item in (incidents or []) if isinstance(item, dict)]
    incident_items.sort(
        key=lambda item: (
            iso_to_ts(item.get("last_seen")),
            iso_to_ts(item.get("first_seen")),
        )
    )
    signature_items = {}
    if isinstance(signatures, dict):
        raw_items = signatures.get("items")
        if isinstance(raw_items, dict):
            signature_items = {
                key: value for key, value in raw_items.items() if isinstance(value, dict)
            }
    incident_by_signature = {}
    for incident in incident_items:
        signature = _signature(incident)
        if signature:
            incident_by_signature[signature] = incident

    with db.write_conn() as conn:
        conn.execute("DELETE FROM alerts")
        conn.execute("DELETE FROM alert_daily")
        conn.execute("DELETE FROM alert_round_seen")
        for run in runs:
            if isinstance(run, dict):
                _upsert_run(conn, run)

        # 只出现在 signatures.json 里的非基线签名也建一行告警。
        for signature, item in signature_items.items():
            if item.get("baseline") or signature in incident_by_signature:
                continue
            _upsert_alert(conn, _signature_incident(signature, item))

        for incident in incident_items:
            signature = _signature(incident)
            if not signature:
                continue
            _upsert_alert(conn, incident)
            round_t = _text(incident.get("last_seen")) or _text(
                incident.get("first_seen")
            ) or round_now
            _insert_samples(conn, incident, round_t, bump_hits=False)

        alert_signatures = [
            row[0] for row in conn.execute("SELECT signature FROM alerts")
        ]
        for signature in alert_signatures:
            item = signature_items.get(signature) or {}
            incident = incident_by_signature.get(signature) or {}
            severity = _text(incident.get("severity"))
            rounds = []
            counts = item.get("counts")
            if isinstance(counts, list):
                for entry in counts:
                    if not isinstance(entry, dict):
                        continue
                    round_t = _text(entry.get("t"))
                    count = _as_int(entry.get("count"))
                    if round_t and count > 0:
                        rounds.append((round_t, count))
            if rounds:
                rounds.sort(key=lambda pair: iso_to_ts(pair[0]))
                for round_t, count in rounds:
                    synthetic = _signature_incident(
                        signature, item, severity=severity, count=count,
                        last_seen=round_t,
                    )
                    _apply_round(
                        conn, synthetic, round_t, check_seen=False, bump_hits=False,
                        update_meta=False,
                    )
            elif incident:
                round_t = _text(incident.get("last_seen")) or _text(
                    incident.get("first_seen")
                ) or round_now
                synthetic = dict(incident)
                synthetic["last_seen"] = round_t
                _apply_round(
                    conn, synthetic, round_t, check_seen=False, bump_hits=False,
                    update_meta=False,
                )

        conn.execute(
            """
            UPDATE alerts SET days_seen = (
                SELECT COUNT(*) FROM alert_daily
                WHERE alert_daily.signature = alerts.signature
            )
            """
        )
        _prune_round_seen(conn)
        for entry in cases or []:
            if not entry:
                continue
            data, raw_text, updated_at = entry
            _upsert_case(conn, data, updated_at=updated_at, raw_text=raw_text)
