"""Alert occurrences, continuous cases, investigation runs and versioned outputs.

The legacy patrol tables still feed the existing UI. These tables are the lifecycle
record used to decide whether a repeated alert reuses a diagnosis, retries a failed
investigation, or opens a new episode after the previous one has recovered.
"""

from __future__ import annotations

import hashlib
import json
import re
import uuid
from typing import Any, Dict, Iterable, List, Optional

from .archive import db
from .config import settings
from .patrol.signature import normalize_message
from .patrol.util import iso_to_ts, now_iso

_RANK = {"忽略": 0, "一般": 1, "严重": 2, "紧急": 3}
_HTTP_OPERATION = re.compile(r"\b(GET|POST|PUT|DELETE|PATCH)\s+(/[^\s,\"?]+)")
_CAUSE_LINE = re.compile(r"^\s*Caused by:\s*(\S+(?:Exception|Error):\s*\S[^\r\n]*)", re.M)
_HTTP_FAILURE = re.compile(r"\b(?:http(?:/\d(?:\.\d)?)?|status(?:[_ ]?code)?)\s*[:=]?\s*([45]\d\d)\b", re.I)
_BUSINESS_LINK = re.compile(r"\b(?:order[_ ]?(?:id|no)|sku(?:id|code)?|uid)\s*[:=]", re.I)


def _json(value: Any, default: Any) -> str:
    try:
        return json.dumps(value, ensure_ascii=False)
    except (TypeError, ValueError):
        return json.dumps(default, ensure_ascii=False)


def _list(value: Any) -> List[Any]:
    if isinstance(value, list):
        return value
    try:
        parsed = json.loads(value or "[]")
        return parsed if isinstance(parsed, list) else []
    except (TypeError, ValueError):
        return []


def _decode_row(row: Dict[str, Any], *fields: str) -> Dict[str, Any]:
    item = dict(row)
    for field in fields:
        try:
            item[field] = json.loads(item.get(field) or "{}")
        except (TypeError, ValueError):
            item[field] = {} if field.endswith("_json") and not field.endswith("s_json") else []
    return item


def _row(conn, sql: str, params=()) -> Optional[Dict[str, Any]]:
    row = conn.execute(sql, params).fetchone()
    return dict(row) if row is not None else None


def _ensure_series(conn, signature: str, now: str, legacy_case_id: str = "") -> Dict[str, Any]:
    existing = _row(conn, "SELECT * FROM alert_series_state WHERE signature = ?", (signature,))
    if existing:
        return existing
    legacy = _row(
        conn,
        "SELECT case_ids, first_seen, last_seen FROM alerts WHERE signature = ?",
        (signature,),
    )
    known = _list((legacy or {}).get("case_ids")) + ([legacy_case_id] if legacy_case_id else [])
    current_case_id = ""
    for case_id in reversed(known):
        if _row(conn, "SELECT id FROM cases WHERE id = ?", (case_id,)):
            current_case_id = case_id
            break
    episode_no = int((_row(conn, "SELECT episode_no FROM cases WHERE id = ?", (current_case_id,)) or {}).get("episode_no") or 1) if current_case_id else 0
    conn.execute(
        "INSERT INTO alert_series_state (signature, current_case_id, last_case_id, "
        "current_episode_no, current_episode_started_at, last_seen_at, updated_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?)",
        (signature, current_case_id or None, current_case_id or None, episode_no,
         (legacy or {}).get("first_seen") or now if current_case_id else None,
         (legacy or {}).get("last_seen") if current_case_id else None, now),
    )
    if current_case_id:
        conn.execute(
            "UPDATE cases SET series_id = COALESCE(NULLIF(series_id, ''), ?), episode_no = COALESCE(episode_no, 1) WHERE id = ?",
            (signature, current_case_id),
        )
    return _row(conn, "SELECT * FROM alert_series_state WHERE signature = ?", (signature,)) or {}


def _case(conn, case_id: Optional[str]) -> Dict[str, Any]:
    return _row(
        conn,
        "SELECT id, status, conclusion, report_title, series_id, episode_no, raw_json FROM cases WHERE id = ?",
        (case_id or "",),
    ) or {}


def _auto_runs(conn, case_id: str) -> List[Dict[str, Any]]:
    rows = conn.execute(
        "SELECT id, status, ended_at FROM investigation_runs WHERE case_id = ? AND trigger_type = 'auto' ORDER BY run_no",
        (case_id,),
    ).fetchall()
    return [dict(item) for item in rows]


def _failed_retry_due(conn, case_id: str, now: str) -> bool:
    runs = _auto_runs(conn, case_id)
    failures = 0
    for run in reversed(runs):
        if run["status"] != "error":
            break
        failures += 1
    last_end = iso_to_ts(runs[-1]["ended_at"]) if failures else 0
    return max(1, failures) <= settings.alert_auto_max_retries and (
        not last_end or iso_to_ts(now) - last_end >= settings.alert_auto_retry_min * 60
    )


def _facts(incident, samples):
    clues = set()
    causes = set()
    operations = set()
    statuses = set()
    for sample in samples:
        if not isinstance(sample, dict):
            continue
        stack = str(sample.get("stack") or "")
        message = str(sample.get("message") or "")
        if re.search(r"^\s*at\s+\S+\(", stack, re.M):
            clues.add("stack")
        if sample.get("trace_id"):
            clues.add("trace")
        if _BUSINESS_LINK.search(message):
            clues.add("business_reference")
        matches = _CAUSE_LINE.findall(stack)
        if matches:
            causes.add(normalize_message(matches[-1]).lower())
        for method, path in _HTTP_OPERATION.findall(message):
            operations.add(method + " " + normalize_message(path))
        statuses.update(_HTTP_FAILURE.findall(message + "\n" + stack))
    row_fields = {str(key).lower() for item in (incident.get("rows") or [])[:5] if isinstance(item, dict) for key in item}
    if row_fields:
        clues.add("business_rows")
    return {
        "service": incident.get("service") or "",
        "severity": incident.get("severity") or "一般",
        "operations": sorted(operations),
        "causes": sorted(causes),
        "http_failures": sorted(statuses),
        "clues": sorted(clues),
        "row_fields": sorted(row_fields),
        "complete_count": not (incident.get("count_estimated") or incident.get("collection_partial")),
    }


def _facts_from_occurrence(occurrence):
    return _decode_row(occurrence, "facts_json")["facts_json"] if occurrence else {}


def _known_sibling_failure(conn, series, occurrence):
    causes = _facts_from_occurrence(occurrence).get("causes", [])
    if len(causes) != 1 or series.get("resolved_at") or int(series.get("current_episode_no") or 0) < 2:
        return None
    rows = conn.execute(
        "SELECT r.case_id, d.id AS diagnosis_id, o.facts_json, c.status "
        "FROM investigation_runs AS r JOIN diagnoses AS d ON d.run_id = r.id "
        "JOIN alert_occurrences AS o ON o.id = r.occurrence_id JOIN cases AS c ON c.id = r.case_id "
        "WHERE r.series_id = ? AND r.case_id != ? AND r.status = 'done' AND d.root_cause_confirmed = 1 "
        "AND r.started_at >= COALESCE((SELECT MAX(started_at) FROM investigation_runs "
        "WHERE series_id = r.series_id AND trigger_reason = 'recurrence'), '') "
        "ORDER BY r.started_at DESC, d.version_no DESC",
        (series["signature"], series.get("current_case_id") or ""),
    )
    return next((dict(row) for row in rows if _facts_from_occurrence(dict(row)).get("causes") == causes), None)


def _recheck_reason(conn, case, occurrence):
    case_id = case["id"]
    diagnosis = _row(conn, "SELECT root_cause_confirmed FROM diagnoses WHERE case_id = ? ORDER BY version_no DESC LIMIT 1", (case_id,))
    legacy = _decode_row(case, "raw_json")["raw_json"]
    if not diagnosis and not legacy.get("diagnosis_status"):
        return "missing_diagnosis"
    root_confirmed = bool(diagnosis["root_cause_confirmed"]) if diagnosis else legacy.get("diagnosis_status") == "confirmed"
    reviewed = [dict(row) for row in conn.execute(
        "SELECT o.* FROM investigation_runs AS r JOIN alert_occurrences AS o ON o.id = r.occurrence_id "
        "WHERE r.case_id = ? AND r.status = 'done' ORDER BY r.run_no DESC", (case_id,)
    )]
    if not reviewed:
        previous = _row(conn, "SELECT * FROM alert_occurrences WHERE case_id = ? AND observed_at < ? ORDER BY observed_at DESC LIMIT 1", (case_id, occurrence["observed_at"]))
        reviewed = [previous] if previous else []
    current = _facts_from_occurrence(occurrence)
    baseline = _facts_from_occurrence(reviewed[0]) if reviewed else {}
    profiles = [_facts_from_occurrence(item) for item in reviewed]
    if not any(profiles):
        profiles = [_facts({}, legacy.get("alert_samples") or [])]

    def added(field):
        return set(current.get(field, [])) - {value for profile in profiles for value in profile.get(field, [])}

    known_causes = {cause for profile in profiles for cause in profile.get("causes", [])}
    if added("causes") and known_causes:
        if root_confirmed and len(known_causes) == len(current.get("causes", [])) == 1:
            return "different_failure"
        return "changed_symptom"
    if any(added(field) and any(profile.get(field) for profile in profiles) for field in ("operations", "http_failures")):
        return "changed_symptom"
    base_count = int(reviewed[0]["count"]) if reviewed else 0
    count = int(occurrence["count"])
    if baseline and (
        _RANK.get(current.get("severity"), 0) > _RANK.get(baseline.get("severity"), 0)
        or (baseline.get("complete_count") and current.get("complete_count") and base_count > 0
            and iso_to_ts(occurrence["last_seen_at"]) > iso_to_ts(reviewed[0]["last_seen_at"])
            and count >= max(base_count * 2, base_count + 5))
    ):
        return "impact_increased"
    if not root_confirmed and any(added(field) for field in ("clues", "causes", "operations", "row_fields", "http_failures")):
        return "new_evidence"
    return ""


def _plan_auto(conn, signature: str, occurrence_id: str, now: str, legacy_case_id: str = "") -> Dict[str, Any]:
    series = _ensure_series(conn, signature, now, legacy_case_id)
    current_case_id = series.get("current_case_id") or ""
    current_case = _case(conn, current_case_id)
    current_status = str(current_case.get("status") or "")
    occurrence = _row(conn, "SELECT * FROM alert_occurrences WHERE id = ?", (occurrence_id,))
    observed = occurrence["last_seen_at"] or now
    resolved_at = series.get("resolved_at")
    diagnosis_id = series.get("current_diagnosis_id") or ""
    previous_id = current_case_id or series.get("last_case_id") or ""
    next_episode = int(series.get("current_episode_no") or 0) + 1
    if occurrence.get("case_id") and occurrence["case_id"] != current_case_id:
        return {"action": "historical"}
    sibling = _known_sibling_failure(conn, series, occurrence)
    if sibling:
        case_id = sibling["case_id"]
        reason = ""
        if sibling["status"] == "done":
            reason = _recheck_reason(conn, _case(conn, case_id), occurrence)
        elif sibling["status"] == "error" and _failed_retry_due(conn, case_id, now):
            reason = "previous_error"
        plan = {"action": "retry" if reason else "historical", "case_id": case_id,
                "diagnosis_id": sibling["diagnosis_id"], "reason": reason, "keep_current_case": True}
    elif current_case_id and current_status in ("running", "created"):
        plan = {"action": "reuse", "case_id": current_case_id, "diagnosis_id": diagnosis_id, "reused": False}
    elif resolved_at and iso_to_ts(observed) <= iso_to_ts(resolved_at):
        conn.execute("UPDATE alert_occurrences SET case_id = ?, diagnosis_id = ? WHERE id = ?",
                     (previous_id or None, diagnosis_id or None, occurrence_id))
        return {"action": "historical"}
    elif not current_case or resolved_at:
        plan = {"action": "create_case", "previous_case_id": previous_id, "episode_no": next_episode,
                "reason": "recurrence" if resolved_at else "first_seen"}
    else:
        reason = ""
        if current_status == "error" and _failed_retry_due(conn, current_case_id, now):
            reason = "previous_error"
        elif current_status == "done":
            reason = _recheck_reason(conn, current_case, occurrence)
        if reason == "different_failure":
            plan = {"action": "create_case", "previous_case_id": current_case_id, "episode_no": next_episode, "reason": reason}
        else:
            plan = {"action": "retry" if reason else "reuse", "case_id": current_case_id, "diagnosis_id": diagnosis_id,
                    "reused": current_status == "done" and not reason, "reason": reason}
    last_seen = series.get("last_seen_at") or ""
    if iso_to_ts(observed) >= iso_to_ts(last_seen):
        conn.execute("UPDATE alert_series_state SET last_seen_at = ?, updated_at = ? WHERE signature = ?", (observed, now, signature))
    if plan.get("case_id"):
        conn.execute(
            "UPDATE alert_occurrences SET case_id = ?, diagnosis_id = ?, updated_at = ? WHERE id = ?",
            (plan["case_id"], plan.get("diagnosis_id") or None, now, occurrence_id),
        )
    return plan


def _record_occurrence(conn, incident: Dict[str, Any], key: str, observed_at: str, samples: List[Dict[str, Any]], now: str) -> str:
    signature = str(incident.get("signature") or "")
    occurrence_id = "occ-" + hashlib.sha1((signature + "|" + key).encode("utf-8")).hexdigest()[:16]
    existing = _row(conn, "SELECT id FROM alert_occurrences WHERE series_id = ? AND occurrence_key = ?", (signature, key))
    if existing:
        return existing["id"]
    clean_samples = [sample for sample in (samples or [])[:3] if isinstance(sample, dict)]
    record_ids = []
    for sample in clean_samples:
        record_id = sample.get("_id") or sample.get("record_id")
        if record_id:
            record_ids.append(str(record_id))
    conn.execute(
        "INSERT INTO alert_occurrences (id, series_id, occurrence_key, observed_at, first_seen_at, last_seen_at, count, count_kind, samples_json, source_record_ids_json, facts_json, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (occurrence_id, signature, key, observed_at, incident.get("first_seen") or observed_at,
         incident.get("last_seen") or observed_at, max(0, int(incident.get("count") or 0)),
         "estimated" if incident.get("count_estimated") else "reported", _json(clean_samples, []),
         _json(record_ids, []), _json(_facts(incident, clean_samples), {}), now, now),
    )
    return occurrence_id


def _resolve_silent(conn, seen: Iterable[str], now: str, coverage=None) -> None:
    seen = set(seen)
    threshold = float(settings.alert_resolve_after_min) * 60
    rows = conn.execute(
        "SELECT s.*, a.service FROM alert_series_state AS s LEFT JOIN alerts AS a ON a.signature = s.signature "
        "WHERE s.current_case_id IS NOT NULL AND s.resolved_at IS NULL"
    ).fetchall()
    for raw in rows:
        series = dict(raw)
        signature = series["signature"]
        if signature in seen:
            continue
        if coverage is not None:
            services, rules = coverage
            if signature.startswith("rule:"):
                if signature not in rules:
                    continue
            elif series["service"] not in services:
                continue
        case = _case(conn, series.get("current_case_id"))
        if str(case.get("status") or "") in ("running", "created", "awaiting_user"):
            continue
        last = series.get("last_seen_at") or series.get("current_episode_started_at") or now
        if iso_to_ts(now) - iso_to_ts(last) < threshold:
            continue
        conn.execute(
            "UPDATE alert_series_state SET resolved_at = ?, resolution_reason = 'quiet_window', lifecycle_status = 'resolved', current_case_id = NULL, last_case_id = COALESCE(last_case_id, current_case_id), updated_at = ? WHERE signature = ?",
            (now, now, series.get("signature")),
        )


def record_round(incidents: Iterable[Dict[str, Any]], round_t: str, samples_by_signature: Optional[Dict[str, List[Dict[str, Any]]]], complete: bool = False, case_hints: Optional[Dict[str, str]] = None, coverage=None) -> Dict[str, Dict[str, Any]]:
    """Record observed batches and return the auto-investigation decision per signature."""
    now = round_t or now_iso()
    plans: Dict[str, Dict[str, Any]] = {}
    seen = set()
    with db.write_conn() as conn:
        for incident in incidents or []:
            signature = str(incident.get("signature") or "")
            if not signature:
                continue
            seen.add(signature)
            occurrence_id = _record_occurrence(conn, incident, "round:" + now, now, (samples_by_signature or {}).get(signature, []), now)
            plan = _plan_auto(conn, signature, occurrence_id, now, (case_hints or {}).get(signature, ""))
            plan["occurrence_id"] = occurrence_id
            plans[signature] = plan
        failed = conn.execute(
            "SELECT s.signature, c.id, c.current_diagnosis_id, "
            "(SELECT o.id FROM alert_occurrences AS o WHERE o.case_id = c.id ORDER BY o.observed_at DESC LIMIT 1) AS occurrence_id "
            "FROM alert_series_state AS s JOIN cases AS c ON c.id = s.current_case_id "
            "WHERE s.resolved_at IS NULL AND c.status = 'error'"
        )
        for row in failed:
            if row["signature"] not in plans and _failed_retry_due(conn, row["id"], now):
                plans[row["signature"]] = {"action": "retry", "case_id": row["id"], "reason": "previous_error",
                                             "occurrence_id": row["occurrence_id"], "diagnosis_id": row["current_diagnosis_id"]}
        if complete or coverage is not None:
            _resolve_silent(conn, seen | set(plans), now, coverage)
    return plans


def resolve_series(signature: str, reason: str = "marked_recovered", when: Optional[str] = None) -> None:
    now = when or now_iso()
    with db.write_conn() as conn:
        series = _ensure_series(conn, signature, now)
        current = _case(conn, series.get("current_case_id"))
        keep_case = str(current.get("status") or "") in ("running", "created", "awaiting_user")
        conn.execute(
            "UPDATE alert_series_state SET resolved_at = ?, resolution_reason = ?, lifecycle_status = 'resolved', current_case_id = ?, last_case_id = COALESCE(last_case_id, current_case_id), updated_at = ? WHERE signature = ?",
            (now, reason, series.get("current_case_id") if keep_case else None, now, signature),
        )


def plan_manual(signature: str, when: Optional[str] = None) -> Dict[str, Any]:
    now = when or now_iso()
    with db.write_conn() as conn:
        series = _ensure_series(conn, signature, now)
        case_id = series.get("current_case_id") or ""
        case = _case(conn, case_id)
        status = str(case.get("status") or "")
        if case_id and status in ("running", "created"):
            return {"action": "blocked", "case_id": case_id, "episode_no": int(case.get("episode_no") or 1)}
        if case_id and not series.get("resolved_at"):
            latest = _row(conn, "SELECT id FROM alert_occurrences WHERE case_id = ? ORDER BY observed_at DESC LIMIT 1", (case_id,)) or {}
            return {"action": "reuse", "case_id": case_id, "episode_no": int(case.get("episode_no") or 1), "occurrence_id": latest.get("id")}
        return {"action": "create_case", "previous_case_id": case_id or series.get("last_case_id") or "", "episode_no": int(series.get("current_episode_no") or 0) + 1,
                "reason": "recurrence" if series.get("resolved_at") else "first_seen"}


def activate_case(case, plan: Dict[str, Any]) -> None:
    now = now_iso()
    signature = str(getattr(case, "alert_signature", "") or "")
    if not signature:
        return
    action = plan.get("action")
    case_id = str(getattr(case, "id", ""))
    episode_no = int(plan.get("episode_no") or getattr(case, "episode_no", 1) or 1)
    previous = str(plan.get("previous_case_id") or getattr(case, "previous_case_id", "") or "")
    case.series_id = signature
    case.investigation_occurrence_id = str(plan.get("occurrence_id") or "")
    case.investigation_reason = str(plan.get("reason") or "")
    with db.write_conn() as conn:
        series = _ensure_series(conn, signature, now)
        resolved_before = str(series.get("resolved_at") or "")
        if action == "create_case":
            conn.execute("UPDATE cases SET series_id = ?, episode_no = ?, previous_case_id = ?, current_run_id = NULL, current_diagnosis_id = NULL WHERE id = ?", (signature, episode_no, previous or None, case_id))
            conn.execute("UPDATE alert_series_state SET current_case_id = ?, last_case_id = ?, current_episode_no = ?, current_episode_started_at = ?, current_diagnosis_id = NULL, resolved_at = NULL, resolution_reason = '', lifecycle_status = 'active', updated_at = ? WHERE signature = ?", (case_id, case_id, episode_no, now, now, signature))
            if plan.get("reason") != "different_failure":
                conn.execute(
                    "UPDATE alert_occurrences SET case_id = ?, updated_at = ? "
                    "WHERE series_id = ? AND case_id IS NULL AND (? = '' OR observed_at >= ?)",
                    (case_id, now, signature, resolved_before, resolved_before),
                )
        elif action in ("reuse", "retry"):
            conn.execute("UPDATE cases SET series_id = COALESCE(NULLIF(series_id, ''), ?) WHERE id = ?", (signature, case_id))
            if not plan.get("keep_current_case"):
                conn.execute("UPDATE alert_series_state SET current_case_id = ?, last_case_id = ?, lifecycle_status = 'active', resolved_at = NULL, updated_at = ? WHERE signature = ?", (case_id, case_id, now, signature))
        occurrence_id = plan.get("occurrence_id")
        if occurrence_id:
            conn.execute("UPDATE alert_occurrences SET case_id = ?, updated_at = ? WHERE id = ?", (case_id, now, occurrence_id))


def begin_run(case) -> str:
    now = now_iso()
    run_id = "run-" + uuid.uuid4().hex[:16]
    signature = str(getattr(case, "series_id", "") or getattr(case, "alert_signature", "") or "")
    with db.write_conn() as conn:
        row = _row(conn, "SELECT COALESCE(MAX(run_no), 0) + 1 AS n FROM investigation_runs WHERE case_id = ?", (case.id,)) or {}
        model = settings.opencode_model if settings.investigation_backend == "opencode" and case.module == "auto_patrol" else settings.model_smart
        conn.execute(
            "INSERT INTO investigation_runs (id, case_id, series_id, run_no, question, trigger_type, status, backend, model, started_at, budget_sec, prompt_version, occurrence_id, trigger_reason) VALUES (?, ?, ?, ?, ?, ?, 'running', ?, ?, ?, ?, ?, ?, ?)",
            (run_id, case.id, signature or None, int(row.get("n") or 1), str(getattr(case, "question", "") or ""), str(getattr(case, "trigger_type", "") or ""), settings.investigation_backend, model, now, int(getattr(case, "investigation_budget_sec", 0) or 0), "incident-investigation-v3", case.investigation_occurrence_id or None, case.investigation_reason),
        )
        conn.execute("UPDATE cases SET series_id = COALESCE(series_id, ?), current_run_id = ? WHERE id = ?", (signature or None, run_id, case.id))
    case.current_run_id = run_id
    return run_id


def finish_run(case, status: str = "", stop_reason: str = "") -> None:
    run_id = str(getattr(case, "current_run_id", "") or "")
    if not run_id:
        return
    final_status = status or str(getattr(case, "status", "") or "error")
    with db.write_conn() as conn:
        conn.execute(
            "UPDATE investigation_runs SET status = ?, ended_at = ?, stop_reason = ?, conclusion = ?, report_title = ?, error_message = ?, evidence_json = ? WHERE id = ?",
            (final_status, now_iso(), stop_reason, str(getattr(case, "conclusion", "") or ""), str(getattr(case, "report_title", "") or ""), str(getattr(case, "conclusion", "") or "") if final_status == "error" else "", _json(case.investigation_evidence or case.evidence, []), run_id),
        )
        if final_status == "done":
            _record_legacy_output_if_missing(conn, case, run_id)


def save_raw_result(case, result):
    run_id = str(getattr(case, "current_run_id", "") or "")
    if not run_id:
        return
    with db.write_conn() as conn:
        conn.execute(
            "UPDATE investigation_runs SET raw_result_json = ? WHERE id = ?",
            (_json(result, {}), run_id),
        )


def previous_investigations(case):
    if not case.alert_signature:
        return []
    conn = db.read_conn()
    if conn is None:
        return []
    try:
        rows = conn.execute(
            "SELECT r.status, r.conclusion, r.stop_reason, r.evidence_json, d.unknowns_json "
            "FROM investigation_runs AS r LEFT JOIN diagnoses AS d ON d.run_id = r.id "
            "WHERE r.case_id IN (?, ?) AND r.id != ? AND r.status IN ('done', 'error') "
            "ORDER BY r.started_at DESC, r.run_no DESC LIMIT 2",
            (case.id, case.previous_case_id, case.current_run_id),
        ).fetchall()
        return [_decode_row(dict(row), "evidence_json", "unknowns_json") for row in rows]
    finally:
        conn.close()


def _insert_output(conn, case, run_id: str, diagnosis_id: str, kind: str, audience: str, payload: Any, rendered: str, renderer_version: str, schema_version: int, now: str) -> str:
    same_run = _row(
        conn,
        "SELECT id FROM case_outputs WHERE run_id = ? AND kind = ?",
        (run_id or "", kind),
    )
    if same_run:
        conn.execute(
            "UPDATE case_outputs SET diagnosis_id = ?, audience = ?, schema_version = ?, "
            "renderer_version = ?, payload_json = ?, rendered_text = ?, created_at = ? WHERE id = ?",
            (diagnosis_id or None, audience, schema_version, renderer_version,
             _json(payload, {}), rendered, now, same_run["id"]),
        )
        return same_run["id"]
    output_id = "out-" + uuid.uuid4().hex[:16]
    previous = _row(conn, "SELECT id FROM case_outputs WHERE case_id = ? AND kind = ? ORDER BY created_at DESC, rowid DESC LIMIT 1", (case.id, kind)) or {}
    conn.execute(
        "INSERT INTO case_outputs (id, case_id, run_id, diagnosis_id, kind, audience, schema_version, renderer_version, payload_json, rendered_text, created_at, supersedes_id) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (output_id, case.id, run_id or None, diagnosis_id or None, kind, audience, schema_version, renderer_version, _json(payload, {}), rendered, now, previous.get("id")),
    )
    return output_id


def _record_legacy_output_if_missing(conn, case, run_id: str) -> None:
    if _row(conn, "SELECT id FROM diagnoses WHERE run_id = ?", (run_id,)):
        return
    now = now_iso()
    diag_id = "diag-" + uuid.uuid4().hex[:14]
    version = int((_row(conn, "SELECT COALESCE(MAX(version_no), 0) + 1 AS n FROM diagnoses WHERE case_id = ?", (case.id,)) or {}).get("n") or 1)
    conn.execute("INSERT INTO diagnoses (id, case_id, run_id, version_no, title, conclusion, diagnosis_status, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)", (diag_id, case.id, run_id, version, str(getattr(case, "report_title", "") or ""), str(getattr(case, "conclusion", "") or getattr(case, "report", "") or ""), str(getattr(case, "diagnosis_status", "") or ""), now))
    _insert_output(conn, case, run_id, diag_id, "chat_brief", "user", {"text": str(getattr(case, "notification_brief", "") or getattr(case, "conclusion", "") or "")}, str(getattr(case, "notification_brief", "") or ""), "legacy-v1", 1, now)
    _insert_output(conn, case, run_id, diag_id, "repair_brief", "repair_ai", {"markdown": str(getattr(case, "repair_context", "") or "")}, str(getattr(case, "repair_context", "") or ""), "legacy-v1", 1, now)
    _insert_output(conn, case, run_id, diag_id, "technical_report", "engineer", {"markdown": str(getattr(case, "report", "") or "")}, str(getattr(case, "report", "") or ""), "legacy-v1", 1, now)
    case.current_diagnosis_id = diag_id
    conn.execute("UPDATE cases SET current_diagnosis_id = ? WHERE id = ?", (diag_id, case.id))


def record_result(case, *, conclusion: str, confirmed: bool, root_confirmed: bool, diagnosis_status: str, code_verified: bool, findings: List[str], unknowns: List[str], handoff: Dict[str, Any], chat_brief: str, repair_context: str, report: str) -> None:
    run_id = str(getattr(case, "current_run_id", "") or "")
    if not run_id:
        run_id = begin_run(case)
    now = now_iso()
    with db.write_conn() as conn:
        diag_id = "diag-" + uuid.uuid4().hex[:14]
        version = int((_row(conn, "SELECT COALESCE(MAX(version_no), 0) + 1 AS n FROM diagnoses WHERE case_id = ?", (case.id,)) or {}).get("n") or 1)
        conn.execute(
            "INSERT INTO diagnoses (id, case_id, run_id, version_no, title, conclusion, direct_confirmed, root_cause_confirmed, diagnosis_status, findings_json, unknowns_json, code_verified, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (diag_id, case.id, run_id, version, str(getattr(case, "report_title", "") or ""), conclusion, int(bool(confirmed)), int(bool(root_confirmed)), diagnosis_status, _json(findings, []), _json(unknowns, []), int(bool(code_verified)), now),
        )
        _insert_output(conn, case, run_id, diag_id, "chat_brief", "user", {"text": chat_brief, "structured": getattr(case, "chat_summary", {}) or {}}, chat_brief, "chat-v2", 2, now)
        _insert_output(conn, case, run_id, diag_id, "repair_brief", "repair_ai", handoff, repair_context, "repair-handoff-v2", 2, now)
        _insert_output(
            conn,
            case,
            run_id,
            diag_id,
            "technical_report",
            "engineer",
            {
                "conclusion": conclusion,
                "diagnosis_status": diagnosis_status,
                "root_cause_confirmed": bool(root_confirmed),
                "code_verified": bool(code_verified),
                "findings": findings,
                "unknowns": unknowns,
                "handoff": handoff,
            },
            report,
            "technical-report-v2",
            2,
            now,
        )
        case.current_diagnosis_id = diag_id
        conn.execute("UPDATE cases SET current_diagnosis_id = ? WHERE id = ?", (diag_id, case.id))
        signature = str(getattr(case, "series_id", "") or getattr(case, "alert_signature", "") or "")
        if signature:
            conn.execute("UPDATE alert_series_state SET current_diagnosis_id = ?, updated_at = ? WHERE signature = ? AND current_case_id = ?", (diag_id, now, signature, case.id))


def record_for_case(case_id: str) -> Optional[Dict[str, Any]]:
    conn = db.read_conn()
    if conn is None:
        return None
    try:
        case = _row(conn, "SELECT * FROM cases WHERE id = ?", (case_id,))
        if not case:
            return None
        series = _row(conn, "SELECT * FROM alert_series_state WHERE signature = ?", (case.get("series_id") or "",)) if case.get("series_id") else None
        return {
            "case": _decode_row(case, "raw_json"),
            "series": _decode_row(series, "match_json") if series else None,
            "occurrences": [
                _decode_row(dict(row), "samples_json", "source_record_ids_json", "facts_json")
                for row in conn.execute("SELECT * FROM alert_occurrences WHERE case_id = ? ORDER BY observed_at", (case_id,)).fetchall()
            ],
            "runs": [_decode_row(dict(row), "evidence_json", "raw_result_json") for row in conn.execute("SELECT * FROM investigation_runs WHERE case_id = ? ORDER BY run_no", (case_id,)).fetchall()],
            "diagnoses": [
                _decode_row(dict(row), "findings_json", "unknowns_json")
                for row in conn.execute("SELECT * FROM diagnoses WHERE case_id = ? ORDER BY version_no DESC", (case_id,)).fetchall()
            ],
            "outputs": [
                _decode_row(dict(row), "payload_json")
                for row in conn.execute("SELECT * FROM case_outputs WHERE case_id = ? ORDER BY created_at DESC, rowid DESC", (case_id,)).fetchall()
            ],
        }
    finally:
        conn.close()


def series_record(signature: str, limit: int = 100) -> Optional[Dict[str, Any]]:
    conn = db.read_conn()
    if conn is None:
        return None
    try:
        series = _row(conn, "SELECT * FROM alert_series_state WHERE signature = ?", (signature,))
        if not series:
            return None
        return {
            "series": _decode_row(series, "match_json"),
            "occurrences": [
                _decode_row(dict(row), "samples_json", "source_record_ids_json", "facts_json")
                for row in conn.execute("SELECT * FROM alert_occurrences WHERE series_id = ? ORDER BY observed_at DESC LIMIT ?", (signature, max(1, min(limit, 500)))).fetchall()
            ],
            "cases": [dict(row) for row in conn.execute("SELECT id, episode_no, previous_case_id, status, current_run_id, current_diagnosis_id, created_at, updated_at FROM cases WHERE series_id = ? ORDER BY episode_no", (signature,)).fetchall()],
        }
    finally:
        conn.close()
