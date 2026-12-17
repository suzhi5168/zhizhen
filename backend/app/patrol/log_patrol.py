"""日志巡检采集器：直调智诊内置 skills/log-query，支持 4 小时分片拉取防截断。"""

import concurrent.futures
import re
import time
from datetime import timedelta

from ..config import settings
from ..redact import redact
from ..tools.skills import log_query
from .signature import (
    alert_codes,
    extract_exception_class,
    first_line,
    make_signature,
    normalize_message,
    root_cause_line,
)
from .state import clear_raw_samples, stash_raw_samples
from .util import log_time_to_iso, now_dt, now_iso

_SERVICE_RE = re.compile(r"roki_ai_aio_([a-z0-9]+)", re.IGNORECASE)
_SERVICES_TTL = 3600
_DEFAULT_SERVICES = ("user", "article", "product", "cookbook", "ai", "service", "goods", "gateway")
_SERVICES_CACHE = {"at": 0.0, "services": []}
_MAX_WORKERS = 4
# 每个签名每轮最多保留 3 条完整样本，供归档库回看。
_RAW_SAMPLE_LIMIT = 3
_RAW_MESSAGE_LIMIT = 4000
_RAW_STACK_LIMIT = 8000


def _raw_sample(row, service, seen_at, message, stack):
    """构造一条完整日志样本；文本保留原文，只做截断。"""
    item = {
        "time": seen_at,
        "service": redact(service),
        "message": redact(message)[:_RAW_MESSAGE_LIMIT],
        "stack": redact(stack)[:_RAW_STACK_LIMIT],
    }
    if row.get("_id"):
        item["record_id"] = str(row.get("_id"))
    if row.get("_index"):
        item["record_index"] = str(row.get("_index"))
    trace_id = redact(str(row.get("trace_id") or "")).strip()
    if trace_id:
        item["trace_id"] = trace_id
    thread = redact(str(row.get("thread") or "")).strip()
    if thread:
        item["thread"] = thread
    logger_class = redact(str(row.get("class") or "")).strip()
    if logger_class:
        item["logger"] = logger_class
    return item


def _row_service(row, fallback="unknown"):
    index = str(row.get("_index") or "")
    match = _SERVICE_RE.search(index)
    if match:
        return match.group(1)
    return str(row.get("service") or fallback or "unknown")


def effective_services(discovered=None):
    """返回实际巡检覆盖的服务列表：若配置了 monitored_services，则按配置过滤。"""
    base = list(discovered) if discovered else list(_SERVICES_CACHE.get("services") or _DEFAULT_SERVICES)
    configured = [str(s).strip() for s in (getattr(settings, "monitored_services", None) or []) if str(s).strip()]
    if not configured:
        return base
    selected = [s for s in configured if s in base] or configured
    return selected


def _list_services():
    """读取 datasources.yaml 日志服务清单，缓存 1 小时并应用监控范围配置。"""
    now = time.time()
    cached = list(_SERVICES_CACHE.get("services") or [])
    if cached and now - float(_SERVICES_CACHE.get("at") or 0) < _SERVICES_TTL:
        return effective_services(cached), None
    try:
        data = log_query.list_services(env=settings.log_env)
    except Exception as exc:  # noqa: BLE001
        data = {"ok": False, "error": str(exc)}

    if data.get("ok") and isinstance(data.get("services"), dict) and data.get("services"):
        services = list(data["services"].keys())
        _SERVICES_CACHE["at"] = now
        _SERVICES_CACHE["services"] = services
        return effective_services(services), None
    if cached:
        return effective_services(cached), "服务清单刷新失败，沿用上次清单：%s" % (data.get("error") or "未知错误")
    return effective_services(list(_DEFAULT_SERVICES)), "服务清单获取失败，使用默认清单：%s" % (
        data.get("error") or "未知错误"
    )


def _fetch_service_window(service, window, limit, slice_minutes):
    try:
        win_sec = log_query.parse_duration_seconds(window)
        if slice_minutes and slice_minutes > 0 and win_sec > slice_minutes * 60:
            data = log_query.query_logs_sliced(
                services=service,
                slice_minutes=slice_minutes,
                level="ERROR",
                last=str(window),
                limit_per_slice=limit,
                order="desc",
                env=settings.log_env,
            )
        else:
            data = log_query.query_logs(
                services=service,
                level="ERROR",
                last=str(window),
                limit=limit,
                order="desc",
                env=settings.log_env,
            )
        return service, data
    except Exception as exc:  # noqa: BLE001
        return service, {"ok": False, "error": str(exc)}


def _fetch_service_range(service, from_text, to_text, limit):
    try:
        data = log_query.query_logs(
            services=service,
            level="ERROR",
            start=from_text,
            end=to_text,
            limit=limit,
            order="desc",
            env=settings.log_env,
        )
        return service, data
    except Exception as exc:  # noqa: BLE001
        return service, {"ok": False, "error": str(exc)}


def _stack_head(stack, limit=5):
    lines = []
    for line in (stack or "").splitlines():
        text = redact(line.strip())[:240]
        if not text:
            continue
        lines.append(text)
        if len(lines) >= limit:
            break
    return lines


def _group_rows(service, rows, keep_raw=False):
    """单服务内归一化并归并签名，返回 {signature: group}。"""
    groups = {}
    for row in rows:
        message = str(row.get("message") or "").strip()
        stack = str(row.get("stack_trace") or "").strip()
        if not message and stack:
            message = first_line(stack, 600)
        row_service = _row_service(row, service)
        logger_class = str(row.get("class") or "")
        cause = root_cause_line(stack)
        if cause:
            exception_class = extract_exception_class(cause, "", logger_class)
        else:
            exception_class = extract_exception_class(message, stack, logger_class)
        signature = make_signature(row_service, exception_class, message, stack)
        seen_at = log_time_to_iso(row.get("time") or row.get("timestamp_local"))
        codes = alert_codes(message + "\n" + stack)

        group = groups.get(signature)
        if group is None:
            head = first_line(message, 140)
            if codes:
                title = "告警 %s %s %s: %s" % ("、".join(codes), row_service, exception_class, head)
            else:
                title = "%s %s: %s" % (row_service, exception_class, head)
            group = {
                "signature": signature,
                "service": row_service,
                "exception_class": exception_class,
                "logger_class": logger_class,
                "title": title,
                "normalized": normalize_message(message),
                "sample": redact(first_line(message, 300)),
                "samples": [],
                "raw_samples": [],
                "stack_head": _stack_head(stack),
                "count": 0,
                "sample_count": 0,
                "first_seen": seen_at,
                "last_seen": seen_at,
                "alert_codes": [],
            }
            groups[signature] = group
        group["count"] += 1
        group["sample_count"] += 1
        if seen_at and seen_at < group["first_seen"]:
            group["first_seen"] = seen_at
        if seen_at and seen_at > group["last_seen"]:
            group["last_seen"] = seen_at
        if len(group["samples"]) < 3:
            sample = redact(first_line(message, 300))
            if sample and sample not in group["samples"]:
                group["samples"].append(sample)
        if keep_raw and len(group["raw_samples"]) < _RAW_SAMPLE_LIMIT and (message or stack):
            raw_sample = _raw_sample(row, row_service, seen_at, message, stack)
            if not any(
                item.get("message") == raw_sample["message"]
                and item.get("stack") == raw_sample["stack"]
                for item in group["raw_samples"]
            ):
                group["raw_samples"].append(raw_sample)
        if not group["stack_head"]:
            group["stack_head"] = _stack_head(stack)
        for code in codes:
            if code not in group["alert_codes"]:
                group["alert_codes"].append(code)
    return groups


def collect(window=None, limit=None, slice_minutes=None):
    """按服务拉 ERROR 日志并按签名归并；大窗口自动按 slice_minutes 分片并行拉取。"""
    clear_raw_samples()
    window = str(window or settings.patrol_log_window or "4h15m").strip()
    limit = max(200, min(int(limit or settings.patrol_log_limit or 500), 500))
    slice_min = settings.patrol_log_slice_min if slice_minutes is None else int(slice_minutes or 0)
    services, services_note = _list_services()
    notes = []
    if services_note:
        notes.append(services_note)

    results = {}
    with concurrent.futures.ThreadPoolExecutor(max_workers=_MAX_WORKERS) as executor:
        futures = [
            executor.submit(_fetch_service_window, service, window, limit, slice_min)
            for service in services
        ]
        for future in concurrent.futures.as_completed(futures):
            service, data = future.result()
            results[service] = data

    items = []
    service_stats = []
    total = 0
    fetched = 0
    truncated = False
    complete = True

    for service in services:
        data = results.get(service) or {}
        rows = data.get("rows") or []
        if not data.get("ok") and not rows:
            complete = False
            note = "服务 %s 日志查询失败：%s" % (
                service,
                data.get("error") or "未知错误",
            )
            notes.append(note)
            service_stats.append(
                {
                    "service": service,
                    "ok": False,
                    "total": 0,
                    "sample": 0,
                    "truncated": False,
                    "error": redact(note),
                }
            )
            continue

        if data.get("partial"):
            complete = False
            notes.append("服务 %s 日志查询 partial=true，本轮结果不完整" % service)

        try:
            service_total = int(data.get("total") or 0)
        except Exception:  # noqa: BLE001
            service_total = 0
        service_total = max(service_total, len(rows))
        sample_count = len(rows)
        slice_count = int(data.get("slice_count") or 1)
        service_truncated = bool(data.get("truncated")) or sample_count < service_total
        if service_truncated:
            truncated = True
            notes.append(
                "服务 %s 日志被截断（%d 切片）：total=%s，本轮样本 %s 条，条数按样本比例估算"
                % (service, slice_count, service_total, sample_count)
            )
        factor = 1.0
        if service_truncated and sample_count > 0:
            factor = float(service_total) / float(sample_count)

        groups = _group_rows(service, rows, keep_raw=True)
        for group in groups.values():
            stash_raw_samples(group.get("signature"), group.get("raw_samples"))
            raw = int(group.get("sample_count") or group.get("count") or 0)
            estimated = raw if factor == 1.0 else int(round(raw * factor))
            group["count"] = max(estimated, raw)
            group["count_estimated"] = bool(service_truncated)
            items.append(group)

        total += service_total
        fetched += sample_count
        service_stats.append(
            {
                "service": service,
                "ok": True,
                "total": service_total,
                "sample": sample_count,
                "slice_count": slice_count,
                "truncated": bool(service_truncated),
                "count_estimated": bool(service_truncated),
                "partial": bool(data.get("partial")),
                "from": data.get("from"),
                "to": data.get("to"),
            }
        )

    items.sort(key=lambda item: (-item["count"], item["signature"]))
    for item in items:
        if not item.get("last_seen"):
            item["last_seen"] = now_iso()
    return {
        "ok": True,
        "complete": complete,
        "window": window,
        "slice_minutes": slice_min,
        "notes": notes,
        "total": total,
        "fetched": fetched,
        "truncated": truncated,
        "partial": not complete,
        "services": service_stats,
        "groups": items,
    }


def learn_baseline(days=7, before_minutes=30, limit=500):
    """拉近 7 天到 30 分钟前的 ERROR，学习历史签名作为基线。"""
    limit = max(100, min(int(limit or 500), 500))
    now = now_dt()
    from_text = (now - timedelta(days=days)).strftime("%Y-%m-%d %H:%M:%S")
    to_text = (now - timedelta(minutes=before_minutes)).strftime("%Y-%m-%d %H:%M:%S")
    services, services_note = _list_services()
    notes = []
    if services_note:
        notes.append(services_note)

    results = {}
    with concurrent.futures.ThreadPoolExecutor(max_workers=_MAX_WORKERS) as executor:
        futures = [
            executor.submit(_fetch_service_range, service, from_text, to_text, limit)
            for service in services
        ]
        for future in concurrent.futures.as_completed(futures):
            service, data = future.result()
            results[service] = data

    signatures = {}
    failed = 0
    for service in services:
        data = results.get(service) or {}
        if not data.get("ok"):
            failed += 1
            notes.append(
                "基线学习：服务 %s 日志查询失败：%s" % (service, data.get("error") or "未知错误")
            )
            continue
        rows = data.get("rows") or []
        groups = _group_rows(service, rows)
        for signature, group in groups.items():
            signatures[signature] = {
                "signature": signature,
                "service": group.get("service"),
                "exception_class": group.get("exception_class"),
                "title": group.get("title"),
                "sample": group.get("sample"),
                "first_seen": group.get("first_seen"),
                "last_seen": group.get("last_seen"),
                "sample_count": group.get("sample_count") or group.get("count") or 0,
            }
    return {
        "ok": failed == 0,
        "from": from_text,
        "to": to_text,
        "notes": notes,
        "services": services,
        "signatures": list(signatures.values()),
        "failed": failed,
    }
