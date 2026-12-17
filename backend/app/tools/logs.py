"""日志取证工具：直调智诊内置 skills/log-query 能力。"""

import re

from ..config import settings
from .skills import log_query

MAX_MSG = 2000
MAX_STACK = 4000
_SERVICE_RE = re.compile(r"roki_ai_aio_([a-z0-9]+)", re.IGNORECASE)


def _row_service(row):
    service = row.get("service") or row.get("service_name") or row.get("app")
    if service:
        return service
    match = _SERVICE_RE.search(str(row.get("_index") or ""))
    return match.group(1) if match else ""


def query_logs(service, level=None, keyword=None, last=None, start=None, end=None, limit=30,
               trace_id=None, thread=None, host=None, code=None, uri=None, offset=0, order="asc"):
    if not service:
        return {"ok": False, "error": "service 必填"}
    if str(order).lower() not in ("asc", "desc"):
        return {"ok": False, "error": "order 只能是 asc 或 desc"}
    try:
        data = log_query.query_logs(
            services=str(service),
            level=level,
            keyword=keyword,
            last=None if (start and end) else (last or "30m"),
            start=start,
            end=end,
            trace_id=trace_id,
            thread=thread,
            host=host,
            code=code,
            uri=uri,
            limit=max(1, min(int(limit or 30), 100)),
            offset=max(0, int(offset or 0)),
            order=str(order).lower(),
            env=settings.log_env,
        )
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": str(exc)}

    rows = []
    content_clipped = False
    for row in data.get("rows") or []:
        message = str(row.get("message") or "")
        stack = str(row.get("stack_trace") or "")
        content_clipped = content_clipped or len(message) > MAX_MSG or len(stack) > MAX_STACK
        rows.append(
            {
                "time": row.get("time") or row.get("timestamp_local"),
                "service": _row_service(row),
                "index": row.get("_index"),
                "level": row.get("level"),
                "thread": row.get("thread"),
                "host": row.get("host"),
                "pod": row.get("pod"),
                "trace_id": row.get("trace_id"),
                "uri": row.get("uri") or row.get("path"),
                "class": row.get("class"),
                "message": message[:MAX_MSG],
                "stack_trace": stack[:MAX_STACK],
            }
        )
    if not data.get("ok") and not rows:
        return {
            "ok": False,
            "error": data.get("error") or "日志查询失败",
            "partial": data.get("partial"),
            "truncated": data.get("truncated"),
        }
    return {
        "ok": bool(data.get("ok")),
        "error": data.get("error"),
        "env": data.get("env"),
        "from": data.get("from"),
        "to": data.get("to"),
        "total": data.get("total"),
        "total_relation": data.get("total_relation"),
        "count": data.get("count"),
        "offset": data.get("offset"),
        "order": data.get("order") or str(order).lower(),
        "next_offset": data.get("next_offset"),
        "truncated": data.get("truncated"),
        "partial": data.get("partial"),
        "data_clipped": content_clipped,
        "rows": rows,
    }
