import logging
import threading
import time

from ..config import settings
from .util import atomic_write_json, iso_to_ts, now_iso, read_json

logger = logging.getLogger(__name__)

SIGNATURE_COUNT_HISTORY = 200
INCIDENT_RETENTION_DAYS = 7
RUN_RETENTION_DAYS = 7

# 采集线程与归档之间的一次性通道：完整样本只在内存里过一手，
# 不进 incidents.json（INCIDENT_FIELDS 白名单里没有 raw_samples）。
_PENDING_RAW_SAMPLES = {}
_PENDING_RAW_LOCK = threading.Lock()


def _select_raw_samples(samples, limit=3):
    """优先留下带 TraceId 的完整样本，其余位置再补普通样本。"""
    items = [item for item in (samples or []) if isinstance(item, dict)]
    traced = [item for item in items if str(item.get("trace_id") or "").strip()]
    plain = [item for item in items if not str(item.get("trace_id") or "").strip()]
    return (traced + plain)[:limit]


def stash_raw_samples(signature, samples):
    """采集完成后暂存本轮完整样本，等 upsert_incident 按签名取走。"""
    if not signature or not isinstance(samples, list):
        return
    items = _select_raw_samples(samples)
    if not items:
        return
    with _PENDING_RAW_LOCK:
        _PENDING_RAW_SAMPLES[signature] = items


def clear_raw_samples():
    with _PENDING_RAW_LOCK:
        _PENDING_RAW_SAMPLES.clear()


def _take_raw_samples(signature):
    if not signature:
        return []
    with _PENDING_RAW_LOCK:
        return _PENDING_RAW_SAMPLES.pop(signature, [])


INCIDENT_FIELDS = (
    "id",
    "kind",
    "title",
    "service",
    "signature",
    "count",
    "count_estimated",
    "sample_count",
    "baseline",
    "severity",
    "base_level",
    "escalated",
    "escalation_reason",
    "escalated_at",
    "alert_rounds",
    "repeat_count",
    "reasons",
    "status",
    "sample",
    "rows",
    "first_seen",
    "last_seen",
    "matched_record",
    "case_id",
    "case_history",
    "conclusion_reused",
    "notified",
    "last_notify_status",
    "last_notify_error",
    "last_notify_at",
    "channel_id",
    "matched_rule_id",
    "action",
    "ai_category",
    "ai_reason",
    "actionable",
)


def _empty_incident():
    return {
        "id": "",
        "kind": "log",
        "title": "",
        "service": "",
        "signature": "",
        "count": 0,
        "count_estimated": False,
        "sample_count": 0,
        "baseline": 0,
        "severity": "一般",
        "base_level": "",
        "escalated": False,
        "escalation_reason": "",
        "escalated_at": None,
        "alert_rounds": 1,
        "repeat_count": 0,
        "reasons": [],
        "status": "新问题",
        "sample": "",
        "rows": [],
        "first_seen": now_iso(),
        "last_seen": now_iso(),
        "matched_record": None,
        "case_id": None,
        "case_history": [],
        "conclusion_reused": False,
        "notified": False,
        "last_notify_status": "",
        "last_notify_error": "",
        "last_notify_at": None,
        "channel_id": "",
        "matched_rule_id": "",
        "action": None,
        "ai_category": None,
        "ai_reason": None,
        "actionable": None,
    }


def normalize_incident(item):
    incident = _empty_incident()
    if isinstance(item, dict):
        for key in INCIDENT_FIELDS:
            if key in item:
                incident[key] = item[key]
    if not isinstance(incident.get("reasons"), list):
        incident["reasons"] = []
    if not isinstance(incident.get("rows"), list):
        incident["rows"] = []
    if not isinstance(incident.get("case_history"), list):
        incident["case_history"] = []
    try:
        incident["alert_rounds"] = max(1, int(incident.get("alert_rounds") or 1))
    except Exception:  # noqa: BLE001
        incident["alert_rounds"] = 1
    try:
        incident["repeat_count"] = max(0, int(incident.get("repeat_count") or 0))
    except Exception:  # noqa: BLE001
        incident["repeat_count"] = 0
    return incident


class PatrolState:
    """值守状态仓库：签名、事件、每轮摘要、规则上次执行时间。"""

    def __init__(self):
        self.dir = settings.patrol_dir
        self.signatures_path = self.dir / "signatures.json"
        self.incidents_path = self.dir / "incidents.json"
        self.runs_path = self.dir / "runs.json"
        self.rules_path = self.dir / "rules.json"
        signatures = read_json(self.signatures_path, {})
        incidents = read_json(self.incidents_path, {})
        runs = read_json(self.runs_path, {})
        rules = read_json(self.rules_path, {})
        self.signatures = signatures.get("items") if isinstance(signatures, dict) else {}
        if not isinstance(self.signatures, dict):
            self.signatures = {}
        self.baseline_at = signatures.get("baseline_at") if isinstance(signatures, dict) else None
        try:
            self.baseline_count = int(
                signatures.get("baseline_signatures")
                if isinstance(signatures, dict)
                else 0
            )
        except Exception:  # noqa: BLE001
            self.baseline_count = 0
        self.incidents = incidents.get("items") if isinstance(incidents, dict) else []
        if not isinstance(self.incidents, list):
            self.incidents = []
        self.runs = runs.get("items") if isinstance(runs, dict) else []
        if not isinstance(self.runs, list):
            self.runs = []
        self.rule_last_run = rules.get("last_run") if isinstance(rules, dict) else {}
        if not isinstance(self.rule_last_run, dict):
            self.rule_last_run = {}
        # 本轮通过 upsert_incident 出现过的告警，save() 时交给归档按 signature 计入当天次数。
        self._touched_incidents = {}
        # 本轮完整日志样本：incident_key -> [样本]，只交给归档，不落 JSON。
        self._raw_samples = {}

    # ---------- signatures ----------
    def get_signature(self, signature):
        item = self.signatures.get(signature)
        return item if isinstance(item, dict) else None

    def is_muted(self, signature):
        item = self.get_signature(signature)
        return bool(item and item.get("muted"))

    def mute_reason(self, signature):
        item = self.get_signature(signature)
        if not item or not item.get("muted"):
            return ""
        return item.get("mute_reason") or ""

    def previous_counts(self, signature, rounds=12):
        item = self.get_signature(signature)
        if not item:
            return []
        counts = item.get("counts") or []
        values = []
        for entry in counts[-rounds:]:
            if isinstance(entry, dict):
                try:
                    values.append(int(entry.get("count") or 0))
                except Exception:  # noqa: BLE001
                    continue
            elif isinstance(entry, (int, float)):
                values.append(int(entry))
        return values

    def record_signature(self, signature, service, exception_class, title, count, seen_at):
        item = self.signatures.get(signature)
        if not isinstance(item, dict):
            item = {
                "signature": signature,
                "service": service or "",
                "exception_class": exception_class or "",
                "title": title or "",
                "first_seen": seen_at,
                "last_seen": seen_at,
                "counts": [],
                "muted": False,
                "mute_reason": "",
                "case_id": None,
                "matched_record": None,
                "last_auto_case_at": None,
                "notified_at": None,
                "baseline": False,
            }
            self.signatures[signature] = item
        item["service"] = service or item.get("service") or ""
        item["exception_class"] = exception_class or item.get("exception_class") or ""
        item["title"] = title or item.get("title") or ""
        item["first_seen"] = item.get("first_seen") or seen_at
        item["last_seen"] = seen_at
        counts = item.get("counts") or []
        counts.append({"t": seen_at, "count": count})
        item["counts"] = counts[-SIGNATURE_COUNT_HISTORY:]
        item["last_count"] = count
        return item

    def record_baseline_signature(self, signature, service, exception_class, title, seen_at):
        """基线学习只记签名，不追加 counts，避免 7 天样本量污染每轮突增判断。"""
        item = self.signatures.get(signature)
        if not isinstance(item, dict):
            item = {
                "signature": signature,
                "service": service or "",
                "exception_class": exception_class or "",
                "title": title or "",
                "first_seen": seen_at or now_iso(),
                "last_seen": seen_at or now_iso(),
                "counts": [],
                "muted": False,
                "mute_reason": "",
                "case_id": None,
                "matched_record": None,
                "last_auto_case_at": None,
                "notified_at": None,
                "baseline": True,
            }
            self.signatures[signature] = item
        else:
            item["baseline"] = True
            item["service"] = service or item.get("service") or ""
            item["exception_class"] = exception_class or item.get("exception_class") or ""
            item["title"] = title or item.get("title") or ""
            item["first_seen"] = item.get("first_seen") or seen_at or now_iso()
            item["last_seen"] = seen_at or item.get("last_seen") or now_iso()
        return item

    def mark_baseline(self, count, when=None):
        self.baseline_at = when or now_iso()
        self.baseline_count = int(count or 0)

    def has_baseline(self):
        return bool(self.baseline_at)

    def baseline_signature_count(self):
        return len(
            [item for item in self.signatures.values() if isinstance(item, dict) and item.get("baseline")]
        )

    def record_zero_round(self, seen_at, exclude, days=7):
        """本轮没出现的历史签名补 0，保证「最近 12 轮均值」按轮次算。"""
        cutoff = time.time() - days * 86400
        for signature, item in self.signatures.items():
            if signature in exclude or signature.startswith("rule:"):
                continue
            if not isinstance(item, dict):
                continue
            if iso_to_ts(item.get("last_seen")) < cutoff:
                continue
            counts = item.get("counts") or []
            if counts and isinstance(counts[-1], dict) and counts[-1].get("t") == seen_at:
                continue
            counts.append({"t": seen_at, "count": 0})
            item["counts"] = counts[-SIGNATURE_COUNT_HISTORY:]

    def set_signature_match(self, signature, matched_record):
        item = self.get_signature(signature)
        if isinstance(item, dict):
            item["matched_record"] = matched_record

    def set_signature_case(self, signature, case_id, started_at, trigger_type="auto"):
        item = self.get_signature(signature)
        if not isinstance(item, dict):
            item = {
                "signature": signature,
                "service": "",
                "exception_class": "",
                "title": "",
                "first_seen": started_at or now_iso(),
                "last_seen": started_at or now_iso(),
                "counts": [],
                "muted": False,
                "mute_reason": "",
                "case_id": None,
                "case_history": [],
                "matched_record": None,
                "last_auto_case_at": None,
                "auto_investigated": False,
                "notified_at": None,
                "baseline": False,
            }
            self.signatures[signature] = item
        item["case_id"] = case_id
        if trigger_type == "auto":
            item["last_auto_case_at"] = started_at or now_iso()
            item["auto_investigated"] = True
        history = item.get("case_history")
        if not isinstance(history, list):
            history = []
        if not any(isinstance(h, dict) and h.get("case_id") == case_id for h in history):
            history.append(
                {
                    "case_id": case_id,
                    "trigger_type": trigger_type,
                    "created_at": started_at or now_iso(),
                }
            )
        item["case_history"] = history[-20:]

    def has_auto_case(self, signature):
        """相同告警只自动排查一次：只要历史已关联过案卷或已触发过自动排查，就不再自动排查。"""
        item = self.get_signature(signature)
        if isinstance(item, dict):
            if item.get("auto_investigated") or item.get("last_auto_case_at") or item.get("case_id"):
                return True
        existing = self.incident_by_signature(signature)
        if isinstance(existing, dict) and existing.get("case_id"):
            return True
        return False

    def auto_case_recent(self, signature, hours=24):
        """兼容旧调用：已去掉 24 小时后重复排查逻辑，等价于 has_auto_case。"""
        return self.has_auto_case(signature)

    def frequency_stats(self, signature, window_min=60, current_count=0, current_ts=None):
        """统计该签名在近 window_min 分钟及历史上的触发轮次与条数（不含 0 条补轮）。"""
        item = self.get_signature(signature)
        counts = (item.get("counts") or []) if isinstance(item, dict) else []
        ref_ts = float(current_ts) if current_ts else 0.0
        positive_entries = []
        for entry in counts:
            if not isinstance(entry, dict):
                continue
            try:
                cnt = int(entry.get("count") or 0)
            except Exception:  # noqa: BLE001
                cnt = 0
            if cnt <= 0:
                continue
            ts = iso_to_ts(entry.get("t"))
            positive_entries.append((ts, cnt))
            if ts > ref_ts:
                ref_ts = ts
        if not ref_ts:
            ref_ts = time.time()
        cutoff = ref_ts - max(1, int(window_min)) * 60
        recent_rounds = 0
        recent_hits = 0
        for ts, cnt in positive_entries:
            if ts >= cutoff:
                recent_rounds += 1
                recent_hits += cnt
        total_rounds = len(positive_entries)
        total_hits = sum(cnt for _ts, cnt in positive_entries)
        if int(current_count or 0) > 0:
            # 供尚未 record_signature 前实时计算本轮合并后的频率
            recent_rounds += 1
            recent_hits += int(current_count)
            total_rounds += 1
            total_hits += int(current_count)
        return {
            "recent_1h_rounds": recent_rounds,
            "recent_1h_hits": recent_hits,
            "total_rounds": max(1, total_rounds) if (total_rounds or current_count) else 0,
            "repeat_count": max(0, total_rounds - 1),
            "total_hits": total_hits,
        }

    def notified_recent(self, signature, hours=6):
        item = self.get_signature(signature)
        if not item or not item.get("notified_at"):
            return False
        return (time.time() - iso_to_ts(item.get("notified_at"))) < hours * 3600

    def set_notified(self, signature, when=None, status="已发送", error=""):
        item = self.get_signature(signature)
        now_val = when or now_iso()
        if isinstance(item, dict):
            if status == "已发送":
                item["notified_at"] = now_val
            item["last_notify_status"] = status
            item["last_notify_error"] = (error or "")[:300]
            item["last_notify_at"] = now_val

    def mute(self, signature, reason):
        item = self.get_signature(signature)
        if not isinstance(item, dict):
            item = {
                "signature": signature,
                "service": "",
                "exception_class": "",
                "title": "",
                "first_seen": now_iso(),
                "last_seen": now_iso(),
                "counts": [],
                "muted": False,
                "mute_reason": "",
                "case_id": None,
                "matched_record": None,
                "last_auto_case_at": None,
                "notified_at": None,
                "baseline": False,
            }
            self.signatures[signature] = item
        item["muted"] = True
        item["mute_reason"] = reason or "人工静默"
        for incident in self.incidents:
            if incident.get("signature") == signature:
                incident["status"] = "已静默"
                incident["severity"] = "忽略"

    def unmute(self, signature):
        item = self.get_signature(signature)
        if isinstance(item, dict):
            item["muted"] = False
            item["mute_reason"] = ""
        for incident in self.incidents:
            if incident.get("signature") == signature and incident.get("status") == "已静默":
                incident["status"] = "新问题"

    # ---------- incidents ----------
    def upsert_incident(self, incident):
        signature = incident.get("signature") if isinstance(incident, dict) else None
        raw_samples = incident.get("raw_samples") if isinstance(incident, dict) else None
        pending_raw = _take_raw_samples(signature)
        if isinstance(raw_samples, list) and raw_samples:
            pending_raw = _select_raw_samples(raw_samples)
        incident = normalize_incident(incident)
        signature = incident.get("signature")
        for index, existing in enumerate(self.incidents):
            if existing.get("signature") == signature:
                incident["id"] = existing.get("id") or incident.get("id")
                incident["first_seen"] = existing.get("first_seen") or incident.get("first_seen")
                incident["notified"] = bool(existing.get("notified")) or bool(incident.get("notified"))
                if not incident.get("last_notify_status") and existing.get("last_notify_status"):
                    incident["last_notify_status"] = existing.get("last_notify_status")
                    incident["last_notify_error"] = existing.get("last_notify_error") or ""
                    incident["last_notify_at"] = existing.get("last_notify_at")
                if not incident.get("case_id"):
                    incident["case_id"] = existing.get("case_id")
                merged_history = []
                seen_cids = set()
                for h in (existing.get("case_history") or []) + (incident.get("case_history") or []):
                    if isinstance(h, dict) and h.get("case_id") and h["case_id"] not in seen_cids:
                        seen_cids.add(h["case_id"])
                        merged_history.append(h)
                incident["case_history"] = merged_history[-20:]
                if not incident.get("escalated_at") and existing.get("escalated_at") and incident.get("escalated"):
                    incident["escalated_at"] = existing.get("escalated_at")
                self.incidents[index] = incident
                self._mark_touched(incident)
                self._remember_raw_samples(incident, pending_raw)
                return incident
        self.incidents.append(incident)
        self._mark_touched(incident)
        self._remember_raw_samples(incident, pending_raw)
        return incident

    def _remember_raw_samples(self, incident, samples):
        """按 incident_key 合并完整样本，优先保留带 TraceId 的样本。"""
        if not isinstance(samples, list) or not samples:
            return
        key = incident.get("id") or ("sig:%s" % (incident.get("signature") or ""))
        existing = self._raw_samples.get(key) or []
        self._raw_samples[key] = _select_raw_samples(samples + existing)

    def raw_samples_for(self, incident):
        key = incident.get("id") or ("sig:%s" % (incident.get("signature") or ""))
        return list(self._raw_samples.get(key, []))

    def _mark_touched(self, incident):
        key = incident.get("id") or ("sig:%s" % (incident.get("signature") or ""))
        self._touched_incidents[key] = incident

    def incident_by_signature(self, signature):
        for incident in self.incidents:
            if incident.get("signature") == signature:
                return incident
        return None

    def incident_payload(self, hours=24):
        cutoff = time.time() - max(1, int(hours)) * 3600
        items = []
        for incident in self.incidents:
            if iso_to_ts(incident.get("last_seen")) < cutoff:
                continue
            items.append(normalize_incident(incident))
        items.sort(key=lambda item: (iso_to_ts(item.get("last_seen")), item.get("count") or 0), reverse=True)
        return items

    # ---------- runs ----------
    def add_run(self, summary):
        self.runs.append(summary)
        self.runs = self.runs[-2000:]

    def last_run(self):
        if not self.runs:
            return {}
        return self.runs[-1] if isinstance(self.runs[-1], dict) else {}

    def runs_since(self, hours=24):
        cutoff = time.time() - max(1, int(hours)) * 3600
        return [run for run in self.runs if iso_to_ts(run.get("t")) >= cutoff]

    def last_errors(self):
        for run in reversed(self.runs):
            if isinstance(run, dict) and run.get("errors") is not None:
                return int(run.get("errors") or 0)
        return 0

    # ---------- rules ----------
    def rule_last_run_ts(self, rule_id):
        try:
            return float(self.rule_last_run.get(rule_id) or 0)
        except Exception:  # noqa: BLE001
            return 0.0

    def set_rule_last_run(self, rule_id, value):
        self.rule_last_run[rule_id] = float(value)

    # ---------- persistence ----------
    def prune(self):
        cutoff = time.time() - INCIDENT_RETENTION_DAYS * 86400
        self.incidents = [
            item for item in self.incidents if iso_to_ts(item.get("last_seen")) >= cutoff
        ]
        run_cutoff = time.time() - RUN_RETENTION_DAYS * 86400
        self.runs = [run for run in self.runs if iso_to_ts(run.get("t")) >= run_cutoff]

    def save(self):
        self.prune()
        atomic_write_json(
            self.signatures_path,
            {
                "items": self.signatures,
                "baseline_at": self.baseline_at,
                "baseline_signatures": self.baseline_signature_count(),
                "updated_at": now_iso(),
            },
        )
        atomic_write_json(self.incidents_path, {"items": self.incidents, "updated_at": now_iso()})
        atomic_write_json(self.runs_path, {"items": self.runs, "updated_at": now_iso()})
        atomic_write_json(self.rules_path, {"last_run": self.rule_last_run, "updated_at": now_iso()})
        error = self._archive()
        if error:
            self._note_archive_error(error)
        return error

    def _archive(self):
        """把当前内存快照写进 SQLite 归档库；失败只记日志，不影响 JSON 持久化。"""
        try:
            from ..archive import writer as archive_writer

            archive_writer.archive_patrol(
                self.runs,
                self.incidents,
                list(self._touched_incidents.values()),
                self.last_run().get("t") or now_iso(),
                raw_samples=self._raw_samples,
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning("归档库写入失败：%s", exc)
            return str(exc) or exc.__class__.__name__
        finally:
            # 失败时也清空，避免把上一轮的告警记到下一轮的 round_t 上。
            self._touched_incidents = {}
            self._raw_samples = {}
        return ""

    def _note_archive_error(self, message):
        """归档失败时写进本轮 notes；下一轮归档会把这行补进库。"""
        try:
            last = self.last_run()
            if not last:
                return
            notes = last.get("notes")
            if not isinstance(notes, list):
                notes = []
                last["notes"] = notes
            note = "归档库写入失败：%s" % message
            if note not in notes:
                notes.append(note)
            atomic_write_json(self.runs_path, {"items": self.runs, "updated_at": now_iso()})
        except Exception as exc:  # noqa: BLE001
            logger.warning("归档失败信息写入 runs.json 失败：%s", exc)
