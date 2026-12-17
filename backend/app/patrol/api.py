from typing import Optional

from fastapi import APIRouter
from pydantic import BaseModel

from ..config import settings
from ..redact import redact_obj
from . import engine, history_stats, notify, receipts, runtime, scheduler
from .state import PatrolState
from .util import atomic_write_json, iso_to_ts, now_iso, read_json, ts_to_iso

router = APIRouter()

# 预估值，单位小时：自动排查完成一次按 1.5 小时、已知问题命中一次按 0.5 小时折算。
EST_HOURS_PER_AUTO_CASE = 1.5
EST_HOURS_PER_KNOWN_HIT = 0.5


class MuteReq(BaseModel):
    reason: str = ""


def _demo_read(name, default):
    data = read_json(settings.demo_dir / name, default)
    return data


def _trend(state, hours):
    buckets = []
    for run in state.runs_since(hours):
        buckets.append(
            {
                "t": run.get("t"),
                "errors": int(run.get("errors") or 0),
                "signatures": int(run.get("signatures") or 0),
                "severe": int(run.get("severe") or 0),
            }
        )
    return {"buckets": buckets}


def _redact_incident(item):
    """只脱敏文本字段，id / case_id / signature 是功能标识，保持原值。"""
    identifiers = ("id", "case_id", "signature")
    result = {}
    for key, value in (item or {}).items():
        if key in identifiers:
            result[key] = value
        else:
            result[key] = redact_obj(value)
    return result


def _incidents(state, hours):
    last = state.last_run()
    return {
        "complete": bool(last.get("complete", True)),
        "notes": redact_obj(last.get("notes") or []),
        "items": [_redact_incident(item) for item in state.incident_payload(hours)],
    }


def _metrics(state):
    incidents = state.incident_payload(24)
    severe = len([item for item in incidents if item.get("severity") == "严重"])
    known = len([item for item in incidents if item.get("status") == "已知问题"])
    auto_cases = 0
    auto_cases_done = 0
    durations = []
    store = runtime.store
    if store is not None:
        for case in list(store.cases.values()):
            if getattr(case, "source", "manual") != "patrol":
                continue
            auto_cases += 1
            if case.status == "done":
                auto_cases_done += 1
                timestamps = [
                    event.get("ts")
                    for event in (case.events or [])
                    if isinstance(event, dict) and isinstance(event.get("ts"), (int, float))
                ]
                if len(timestamps) >= 2:
                    durations.append(max(timestamps) - min(timestamps))
    avg_seconds = 0
    if durations:
        avg_seconds = round(float(sum(durations)) / float(len(durations)), 1)
    saved_hours = round(
        auto_cases_done * EST_HOURS_PER_AUTO_CASE + known * EST_HOURS_PER_KNOWN_HIT, 1
    )
    return {
        "patrol_runs": len(state.runs),
        "incidents_24h": len(incidents),
        "severe_24h": severe,
        "auto_cases": auto_cases,
        "auto_cases_done": auto_cases_done,
        "avg_case_seconds": avg_seconds,
        "known_hits": known,
        "est_saved_hours": saved_hours,
    }


def build_status(state=None):
    state = state or PatrolState()
    last = state.last_run()
    last_at = last.get("t")
    sched = scheduler.get_schedule_info()
    schedule_health = scheduler.health()
    return {
        "enabled": bool(settings.patrol_enabled),
        "demo": bool(settings.demo_mode),
        "schedule_mode": sched["mode"],
        "schedule_slots": sched["slots"],
        "interval_min": settings.patrol_interval_min,
        "rule_interval_min": settings.patrol_rule_interval_min,
        "log_window": settings.patrol_log_window,
        "log_slice_min": settings.patrol_log_slice_min,
        "last_run_at": last_at,
        "last_slot_at": sched["last_slot_at"],
        "next_run_at": sched["next_run_at"],
        "running": engine.is_running(),
        "scheduler_active": schedule_health["active"],
        "overdue": schedule_health["overdue"],
        "overdue_since": schedule_health["overdue_since"],
        "overdue_reason": schedule_health["overdue_reason"],
        "notify_configured": notify.configured(),
        "auto_case_enabled": bool(settings.patrol_auto_case),
        "baseline_ready": bool(state.has_baseline()),
        "baseline_signatures": int(state.baseline_signature_count()),
        "last_error": redact_obj(engine.last_error() or (last.get("error") or "")),
        "recent_receipts": receipts.latest(6),
    }


@router.get("/api/patrol/status")
async def patrol_status():
    if settings.demo_mode:
        data = _demo_read("status.json", {})
        if not isinstance(data, dict):
            data = {}
        defaults = {
            "enabled": False,
            "demo": True,
            "interval_min": settings.patrol_interval_min,
            "rule_interval_min": settings.patrol_rule_interval_min,
            "last_run_at": None,
            "next_run_at": now_iso(),
            "running": False,
            "notify_configured": False,
            "auto_case_enabled": False,
            "baseline_ready": False,
            "baseline_signatures": 0,
            "last_error": "",
        }
        for key, value in defaults.items():
            data.setdefault(key, value)
        data["demo"] = True
        return data
    return build_status()


@router.post("/api/patrol/run")
async def patrol_run():
    if settings.demo_mode:
        return {"started": False, "reason": "演示模式不执行巡检"}
    # 人工点「立即巡检」：对账规则也立刻跑，不受规则间隔限制。
    return await engine.trigger_run("manual")


@router.post("/api/patrol/bootstrap")
async def patrol_bootstrap():
    if settings.demo_mode:
        return {"started": False, "reason": "演示模式不执行基线学习"}
    return await engine.trigger_bootstrap()


@router.get("/api/patrol/incidents")
async def patrol_incidents(hours: int = 24):
    hours = max(1, min(int(hours or 24), 168))
    if settings.demo_mode:
        data = _demo_read("incidents.json", {"complete": True, "notes": [], "items": []})
        if not isinstance(data, dict):
            data = {"complete": True, "notes": [], "items": []}
        data.setdefault("complete", True)
        data.setdefault("notes", [])
        data.setdefault("items", [])
        return data
    return _incidents(PatrolState(), hours)


@router.get("/api/patrol/trend")
async def patrol_trend(hours: int = 24):
    hours = max(1, min(int(hours or 24), 168))
    if settings.demo_mode:
        data = _demo_read("trend.json", {"buckets": []})
        if not isinstance(data, dict):
            data = {"buckets": []}
        data.setdefault("buckets", [])
        return data
    return _trend(PatrolState(), hours)


@router.post("/api/patrol/signatures/{signature}/mute")
async def mute_signature(signature: str, req: Optional[MuteReq] = None):
    if settings.demo_mode:
        return {"ok": False, "reason": "演示模式只读"}
    state = PatrolState()
    state.mute(signature, (req.reason if req else "") or "人工静默")
    state.save()
    return {"ok": True}


@router.post("/api/patrol/signatures/{signature}/unmute")
async def unmute_signature(signature: str):
    if settings.demo_mode:
        return {"ok": False, "reason": "演示模式只读"}
    state = PatrolState()
    state.unmute(signature)
    state.save()
    return {"ok": True}


@router.get("/api/stats/history")
async def stats_history():
    if settings.demo_mode:
        data = _demo_read(
            "history.json",
            {"total": 0, "months": [], "categories": [], "recurring": [], "open": []},
        )
        if not isinstance(data, dict):
            data = {"total": 0, "months": [], "categories": [], "recurring": [], "open": []}
        return data
    return history_stats.scan()


@router.get("/api/metrics")
async def metrics():
    if settings.demo_mode:
        data = _demo_read(
            "metrics.json",
            {
                "patrol_runs": 0,
                "incidents_24h": 0,
                "severe_24h": 0,
                "auto_cases": 0,
                "auto_cases_done": 0,
                "avg_case_seconds": 0,
                "known_hits": 0,
                "est_saved_hours": 0,
            },
        )
        if not isinstance(data, dict):
            data = {}
        defaults = {
            "patrol_runs": 0,
            "incidents_24h": 0,
            "severe_24h": 0,
            "auto_cases": 0,
            "auto_cases_done": 0,
            "avg_case_seconds": 0,
            "known_hits": 0,
            "est_saved_hours": 0,
        }
        for key, value in defaults.items():
            data.setdefault(key, value)
        return data
    return _metrics(PatrolState())


@router.post("/api/patrol/snapshot")
async def patrol_snapshot():
    if settings.demo_mode:
        return {"ok": False, "reason": "演示模式不生成快照"}
    state = PatrolState()
    incidents = _incidents(state, 24)
    trend = _trend(state, 24)
    history = history_stats.scan(force=True)
    metrics_data = _metrics(state)
    status_data = build_status(state)

    cases = []
    store = runtime.store
    if store is not None:
        for case in store.cases.values():
            if getattr(case, "source", "manual") != "patrol":
                continue
            item = case.snapshot()
            item["source"] = "patrol"
            cases.append(item)
    cases.sort(key=lambda item: item.get("created_at") or "", reverse=True)

    payloads = {
        "incidents.json": incidents,
        "trend.json": trend,
        "history.json": history,
        "metrics.json": metrics_data,
        "status.json": status_data,
        "cases.json": cases,
        "meta.json": {"generated_at": now_iso()},
    }
    sign_ids = [(item.get("id"), item.get("case_id")) for item in (incidents.get("items") or [])]
    case_ids = [item.get("id") for item in cases]
    for name, data in payloads.items():
        safe = redact_obj(data)
        # id / case_id 是功能标识，不参与脱敏，否则演示模式的案卷链接打不开。
        if name == "incidents.json":
            for item, ids in zip(safe.get("items") or [], sign_ids):
                item["id"] = ids[0]
                item["case_id"] = ids[1]
        if name == "cases.json":
            for item, case_id in zip(safe, case_ids):
                item["id"] = case_id
        atomic_write_json(settings.demo_dir / name, safe)
    return {
        "ok": True,
        "dir": str(settings.demo_dir),
        "incidents": len(incidents.get("items") or []),
        "cases": len(cases),
    }


# ---------- 演示模式下 /api/cases 从快照读 ----------
def demo_case_summaries():
    cases = _demo_read("cases.json", [])
    if not isinstance(cases, list):
        return []
    items = []
    for case in cases:
        if not isinstance(case, dict):
            continue
        items.append(
            {
                "id": case.get("id"),
                "question": str(case.get("question") or "")[:120],
                "status": case.get("status") or "",
                "source": case.get("source") or "patrol",
                "created_at": case.get("created_at") or "",
                "domain": (case.get("plan") or {}).get("domain") or "",
            }
        )
    items.sort(key=lambda item: item.get("created_at") or "", reverse=True)
    return items[:50]


def demo_case_detail(case_id):
    cases = _demo_read("cases.json", [])
    if not isinstance(cases, list):
        return None
    for case in cases:
        if isinstance(case, dict) and case.get("id") == case_id:
            return case
    return None
