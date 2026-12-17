"""准备可用于排查上下文的日志证据。"""

import json
import re

from .patrol.util import log_time_to_iso

_TRACE_FIELD = re.compile(
    r'\btrace[_-]?id["\']?(?:\s*[:=：]\s*|\s+)["\']?([A-Za-z0-9_-]{8,128})',
    re.I,
)
_SERVICE_FIELD = re.compile(r'(?:服务(?:名)?|service)\s*[:=：]\s*([a-z][a-z0-9_-]*)', re.I)
_THREAD_FIELD = re.compile(
    r'(?:\bthread(?:[_-]?name)?|线程(?:名)?)["\']?\s*[:=：]\s*["\']?([^\s,;"\']{2,160})',
    re.I,
)
_TIME_FIELD = re.compile(r'\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:\d{2})?')
_SENSITIVE_KEY = r"authorization|cookie|set-cookie|[\w-]*token|api[_-]?key|password|passwd|secret|sign(?:ature)?|mobile|phone|手机号"
_SECRET_LINE = re.compile(
    r'(?im)(["\']?\b(?:authorization|cookie|set-cookie)\b["\']?\s*[:=：]\s*)[^\r\n]+'
)
_SECRET_VALUE = re.compile(
    r'(?i)(["\']?\b(?:' + _SENSITIVE_KEY + r')\b["\']?\s*[:=：]\s*)'
    r'(?:"(?:\\.|[^"\\])*(?:"|$)|\'(?:\\.|[^\'\\])*(?:\'|$)|[^\s,;}&]+)'
)
_PHONE = re.compile(r"(?<!\d)1[3-9]\d{9}(?!\d)")


def safe_excerpt(value, limit=None):
    text = _SECRET_LINE.sub(r"\1[已隐藏]", str(value or ""))
    text = _SECRET_VALUE.sub(r"\1[已隐藏]", text)
    text = _PHONE.sub("[手机号已隐藏]", text)
    return text if limit is None else text[:limit]


def safe_observation(value):
    if isinstance(value, dict):
        return {
            key: "[已隐藏]" if re.fullmatch(_SENSITIVE_KEY, str(key), re.I) else safe_observation(item)
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [safe_observation(item) for item in value]
    return safe_excerpt(value) if isinstance(value, str) else value


def tool_payload(result, limit=12000):
    """保留结果边界和一段结构化的证据样本，避免预览变成半截 JSON。"""
    data = safe_observation(result)
    raw = json.dumps(data, ensure_ascii=False)
    if len(raw) <= limit:
        return raw
    metadata = {}
    if isinstance(data, dict):
        metadata = {
            key: data[key] for key in (
                "ok", "partial", "truncated", "data_clipped", "from", "to", "count",
                "total", "total_relation", "next_offset", "rows_shown", "database", "branch", "commit",
            )
            if key in data
        }
    metadata["tool_preview_truncated"] = True
    for field, shown_key, omitted_key in (
        ("rows", "rows_shown", "rows_omitted"),
        ("columns", "columns_shown", "columns_omitted"),
        ("tables", "tables_shown", "tables_omitted"),
    ):
        values = data.get(field) if isinstance(data, dict) else None
        if not isinstance(values, list):
            continue
        selected = []
        for value in values:
            candidate = {**metadata, field: selected + [value]}
            if len(json.dumps(candidate, ensure_ascii=False, default=str)) > limit:
                break
            selected.append(value)
        if selected:
            metadata[field] = selected
            metadata[shown_key] = len(selected)
            metadata[omitted_key] = len(values) - len(selected)
        break
    if not any(field in metadata for field in ("rows", "columns", "tables")):
        budget = max(0, limit - len(json.dumps(metadata, ensure_ascii=False)) - 200)
        metadata["preview"] = raw[:budget]
    return json.dumps(metadata, ensure_ascii=False)


def attach_alert_samples(case, samples, service=""):
    case.alert_samples = [
        {
            "time": item.get("time") or item.get("log_time") or item.get("last_seen") or "",
            "service": item.get("service") or service,
            "trace_id": item.get("trace_id") or "",
            "thread": item.get("thread") or "",
            "host": item.get("host") or "",
            "class": item.get("class") or item.get("logger") or "",
            "message": safe_excerpt(item.get("message") or item.get("content"), 4000),
            "stack": safe_excerpt(item.get("stack"), 8000),
        }
        for item in (samples or [])[:3] if isinstance(item, dict)
    ]


def request_seeds(case):
    if case.alert_samples:
        return case.alert_samples
    # 直接粘贴告警的对话也使用同一路径。
    question = case.question or ""
    trace = _TRACE_FIELD.search(question)
    service = _SERVICE_FIELD.search(question)
    observed_at = _TIME_FIELD.search(question)
    if not trace and not (service and observed_at):
        return []
    thread = _THREAD_FIELD.search(question)
    try:
        observed_time = log_time_to_iso(observed_at.group(0)) if observed_at else ""
    except (TypeError, ValueError):
        observed_time = ""
    return [{
        "trace_id": trace.group(1) if trace else "",
        "time": observed_time,
        "service": service.group(1) if service else "",
        "thread": thread.group(1) if thread else "",
    }]
