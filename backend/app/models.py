import asyncio
import json
import time
from datetime import datetime


class Case:
    def __init__(self, case_id, question, module="auto_patrol", audience="dev"):
        self.id = case_id
        self.question = question
        self.status = "created"
        self.source = "manual"
        self.module = module or "auto_patrol"
        self.audience = audience or "dev"
        self.alert_signature = ""
        self.series_id = ""
        self.episode_no = 1
        self.previous_case_id = ""
        self.current_run_id = ""
        self.current_diagnosis_id = ""
        self.investigation_occurrence_id = ""
        self.investigation_reason = ""
        self.chat_summary = {}
        self.trigger_type = "manual"
        self.created_at = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        self.history = []
        self.alert_samples = []
        self.request_evidence = []
        self.diagnosis_status = ""
        self.investigation_budget_sec = 0
        self.budget_exhausted = False
        self.plan = None
        self.evidence = []
        self.hypotheses = []
        self.verdicts = []
        self.conclusion = ""
        self.risk_assessment = None
        self.verification = []
        self.report = ""
        self.report_title = ""
        self.investigation_backend = ""
        self.investigation_evidence = []
        self.notification_brief = ""
        self.repair_context = ""
        self.knowledge = []
        self.knowledge_approved = None
        self.archive_path = ""
        self.events = []
        self.on_event = None
        self._subscribers = []

    def emit(self, event_type, payload=None):
        event = {"seq": len(self.events), "type": event_type, "ts": time.time()}
        if payload:
            event.update(payload)
        self.events.append(event)
        for queue in list(self._subscribers):
            try:
                queue.put_nowait(event)
            except asyncio.QueueFull:
                pass
        if self.on_event:
            try:
                self.on_event()
            except Exception:  # noqa: BLE001
                pass
        return event

    def subscribe(self):
        queue = asyncio.Queue(maxsize=2000)
        self._subscribers.append(queue)
        return queue

    def unsubscribe(self, queue):
        if queue in self._subscribers:
            self._subscribers.remove(queue)

    def to_dict(self):
        return {
            "id": self.id,
            "question": self.question,
            "status": self.status,
            "source": self.source,
            "module": self.module,
            "audience": self.audience,
            "alert_signature": self.alert_signature,
            "series_id": self.series_id,
            "episode_no": self.episode_no,
            "previous_case_id": self.previous_case_id,
            "current_run_id": self.current_run_id,
            "current_diagnosis_id": self.current_diagnosis_id,
            "investigation_occurrence_id": self.investigation_occurrence_id,
            "investigation_reason": self.investigation_reason,
            "chat_summary": self.chat_summary,
            "trigger_type": self.trigger_type,
            "created_at": self.created_at,
            "history": self.history,
            "alert_samples": self.alert_samples,
            "request_evidence": self.request_evidence,
            "diagnosis_status": self.diagnosis_status,
            "investigation_budget_sec": self.investigation_budget_sec,
            "budget_exhausted": self.budget_exhausted,
            "plan": self.plan,
            "evidence": self.evidence,
            "hypotheses": self.hypotheses,
            "verdicts": self.verdicts,
            "conclusion": self.conclusion,
            "risk_assessment": self.risk_assessment,
            "verification": self.verification,
            "report": self.report,
            "report_title": self.report_title,
            "investigation_backend": self.investigation_backend,
            "investigation_evidence": self.investigation_evidence,
            "notification_brief": self.notification_brief,
            "repair_context": self.repair_context,
            "knowledge": self.knowledge,
            "knowledge_approved": self.knowledge_approved,
            "archive_path": self.archive_path,
            "events": self.events,
        }

    @classmethod
    def from_dict(cls, data):
        case = cls(data.get("id") or "c0", data.get("question") or "")
        for key in (
            "status", "source", "module", "audience", "alert_signature", "series_id", "episode_no",
            "previous_case_id", "current_run_id", "current_diagnosis_id", "trigger_type", "created_at",
            "investigation_occurrence_id", "investigation_reason",
            "chat_summary",
            "history", "alert_samples", "request_evidence", "diagnosis_status", "plan", "evidence", "hypotheses",
            "investigation_budget_sec", "budget_exhausted",
            "verdicts", "conclusion", "risk_assessment", "verification", "report", "report_title",
            "investigation_backend", "investigation_evidence", "notification_brief", "repair_context",
            "knowledge", "knowledge_approved", "archive_path", "events",
        ):
            if key in data:
                setattr(case, key, data[key])
        return case

    def snapshot(self):
        return {
            "id": self.id,
            "question": self.question,
            "status": self.status,
            "diagnosis_status": self.diagnosis_status,
            "investigation_budget_sec": self.investigation_budget_sec,
            "budget_exhausted": self.budget_exhausted,
            "source": self.source,
            "module": self.module,
            "audience": self.audience,
            "alert_signature": self.alert_signature,
            "series_id": self.series_id,
            "episode_no": self.episode_no,
            "previous_case_id": self.previous_case_id,
            "current_run_id": self.current_run_id,
            "current_diagnosis_id": self.current_diagnosis_id,
            "investigation_reason": self.investigation_reason,
            "trigger_type": self.trigger_type,
            "created_at": self.created_at,
            "history": self.history,
            "plan": self.plan,
            "hypotheses": self.hypotheses,
            "verdicts": self.verdicts,
            "conclusion": self.conclusion,
            "risk_assessment": self.risk_assessment,
            "verification": self.verification,
            "report": self.report,
            "report_title": self.report_title,
            "investigation_backend": self.investigation_backend,
            "notification_brief": self.notification_brief,
            "chat_summary": self.chat_summary,
            "has_repair_context": bool(self.repair_context),
            "knowledge": self.knowledge,
            "knowledge_approved": self.knowledge_approved,
            "archive_path": self.archive_path,
            "event_count": len(self.events),
        }

    def summary(self):
        return {
            "id": self.id,
            "question": self.question[:120],
            "status": self.status,
            "diagnosis_status": self.diagnosis_status,
            "budget_exhausted": self.budget_exhausted,
            "source": self.source,
            "module": self.module,
            "audience": self.audience,
            "created_at": self.created_at,
            "domain": (self.plan or {}).get("domain") or "",
        }


def dump_json(data, limit=None):
    text = json.dumps(data, ensure_ascii=False)
    if limit and len(text) > limit:
        return text[:limit]
    return text
