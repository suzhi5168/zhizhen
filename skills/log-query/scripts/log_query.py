#!/usr/bin/env python3
"""智诊内置 Kibana 只读日志查询能力（CLI + Python 模块双形态）。"""

import argparse
import base64
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

_SKILLS_DIR = str(Path(__file__).resolve().parents[2])
if _SKILLS_DIR not in sys.path:
    sys.path.insert(0, _SKILLS_DIR)

from _common.config_loader import ConfigError, is_filled, load_datasources, load_secrets, mask_secrets

try:
    from zoneinfo import ZoneInfo
except ImportError:  # pragma: no cover
    ZoneInfo = None  # type: ignore

MAX_WINDOW = timedelta(days=7)
MAX_LIMIT = 500
MAX_RESULT_WINDOW = 10000
HTTP_TIMEOUT = 25
SEARCH_TIMEOUT = "15s"
MAX_RESPONSE_BYTES = 20 * 1024 * 1024
INDEX_PATTERN = re.compile(r"^[a-z0-9][a-z0-9_*-]*$")
FIELD_NAME = re.compile(r"^[@A-Za-z_][@A-Za-z0-9_.-]*$")
_CAPS_CACHE_TTL = 600
_CAPS_CACHE: Dict[Tuple[str, str], Tuple[float, Dict[str, Any]]] = {}


class LogError(Exception):
    """Kibana 查询或配置错误。"""


class _Parser(argparse.ArgumentParser):
    def error(self, message):
        raise ValueError(message)


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        # 禁止向重定向目标转发凭证。
        return None


def _get_tz(tz_name: str):
    name = (tz_name or "Asia/Shanghai").strip()
    if ZoneInfo is not None:
        try:
            return ZoneInfo(name)
        except Exception:  # noqa: BLE001
            pass
    if name in ("Asia/Shanghai", "Asia/Chongqing", "PRC", "CST"):
        return timezone(timedelta(hours=8))
    if name in ("UTC", "Etc/UTC"):
        return timezone.utc
    raise ValueError("不支持的时区: %s" % name)


def _load_logs_section() -> Dict[str, Any]:
    ds = load_datasources()
    section = ds.get("logs")
    if not isinstance(section, dict) or not isinstance(section.get("envs"), dict):
        raise LogError("datasources.yaml 缺少 logs.envs 配置")
    return section


def _resolve_env(section: Dict[str, Any], name: Optional[str]) -> Tuple[str, Dict[str, Any]]:
    env_name = name or section.get("default")
    envs = section.get("envs") or {}
    conf = envs.get(env_name)
    if not isinstance(conf, dict):
        raise ValueError("未知日志环境: %s，可选: %s" % (env_name, ", ".join(envs) or "无"))
    url = urllib.parse.urlsplit(str(conf.get("url") or ""))
    if url.scheme not in ("http", "https") or not url.netloc or url.username or url.password or url.query or url.fragment:
        raise ValueError("日志地址必须是无内嵌凭证、无查询参数的 HTTP/HTTPS Kibana 地址")
    services = conf.get("services") or {}
    if not isinstance(services, dict) or not services:
        raise ValueError("日志环境未配置 services")
    for pattern in services.values():
        if not isinstance(pattern, str) or not INDEX_PATTERN.fullmatch(pattern) or pattern.startswith("."):
            raise ValueError("日志索引配置不合法: %s" % pattern)
    fields = conf.get("fields") or {}
    if not isinstance(fields, dict) or not fields.get("timestamp"):
        raise ValueError("日志环境未配置时间字段")
    if any(not isinstance(field, str) or not FIELD_NAME.fullmatch(field) for field in fields.values()):
        raise ValueError("日志字段配置不合法")
    _get_tz(str(conf.get("timezone") or "Asia/Shanghai"))
    return str(env_name), conf


def _auth_headers(env_name: str) -> Tuple[Dict[str, str], List[str]]:
    secrets = load_secrets()
    logs_sec = secrets.get("logs") if isinstance(secrets.get("logs"), dict) else {}
    env_sec = logs_sec.get(env_name) if isinstance(logs_sec.get(env_name), dict) else {}

    api_key = os.getenv("ZHIZHEN_LOG_API_KEY", "").strip()
    if not api_key and is_filled(env_sec.get("api_key")):
        api_key = str(env_sec.get("api_key")).strip()

    username = os.getenv("ZHIZHEN_LOG_USERNAME", "").strip()
    if not username and is_filled(env_sec.get("username")):
        username = str(env_sec.get("username")).strip()

    password = os.getenv("ZHIZHEN_LOG_PASSWORD", "").strip()
    if not password and is_filled(env_sec.get("password")):
        password = str(env_sec.get("password")).strip()

    sensitive = [v for v in (api_key, password) if v]
    if api_key:
        return {"Authorization": "ApiKey " + api_key}, sensitive
    if username and password:
        raw = "%s:%s" % (username, password)
        encoded = base64.b64encode(raw.encode("utf-8")).decode("ascii")
        return {"Authorization": "Basic " + encoded}, sensitive + [encoded]
    return {}, sensitive


def _select_services(conf: Dict[str, Any], values: Sequence[str]) -> Tuple[List[str], str]:
    raw_list = [values] if isinstance(values, str) else list(values or [])
    names = list(dict.fromkeys(part.strip() for item in raw_list for part in str(item).split(",") if part.strip()))
    if not names:
        raise ValueError("必须指定 service；跨服务查询请显式使用 all")
    if "all" in names:
        if len(names) != 1:
            raise ValueError("all 不能与具体服务同时指定")
        names = list(conf["services"].keys())
    unknown = [name for name in names if name not in conf["services"]]
    if unknown:
        raise ValueError("未知服务 %s，可选: %s, all" % (", ".join(unknown), ", ".join(conf["services"])))
    return names, ",".join(conf["services"][name] for name in names)


def _proxy_request(env_name: str, conf: Dict[str, Any], indices: str, operation: str, body: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    if operation not in ("_field_caps", "_search"):
        raise ValueError("仅支持只读日志查询端点")
    path = indices + "/" + operation
    params = {"ignore_unavailable": "true", "allow_no_indices": "true"}
    if operation == "_field_caps":
        params["fields"] = "*"
    else:
        params["preference"] = "zhizhen-logs"
    path += "?" + urllib.parse.urlencode(params)
    query = urllib.parse.urlencode({"path": path, "method": "GET" if body is None else "POST"})
    url = str(conf["url"]).rstrip("/") + "/api/console/proxy?" + query
    headers = {
        "kbn-xsrf": "zhizhen-log-query",
        "Content-Type": "application/json",
        "Accept": "application/json",
    }
    auth, sensitive = _auth_headers(env_name)
    headers.update(auth)
    data = b"" if body is None else json.dumps(body, ensure_ascii=False).encode("utf-8")
    request = urllib.request.Request(url, data=data, headers=headers, method="POST")
    try:
        with urllib.request.build_opener(_NoRedirect).open(request, timeout=HTTP_TIMEOUT) as response:
            raw = response.read(MAX_RESPONSE_BYTES + 1)
        if len(raw) > MAX_RESPONSE_BYTES:
            raise LogError("响应超过 20 MiB，请缩小时间窗口或条数")
        result = json.loads(raw)
        if not isinstance(result, dict):
            raise LogError("Kibana 返回非 JSON 对象")
        if result.get("error"):
            raise LogError("Elasticsearch 查询失败；请检查索引和字段映射")
        required_key = "fields" if operation == "_field_caps" else "hits"
        if required_key not in result:
            raise LogError("Kibana 响应缺少查询结果，无法判定是否存在日志")
        return result
    except urllib.error.HTTPError as exc:
        if exc.code in (301, 302, 303, 307, 308, 401, 403):
            raise LogError("Kibana 需要认证或权限不足，请在 config/secrets.yaml 配置只读凭证（HTTP %d）" % exc.code)
        raise LogError("Kibana 查询失败（HTTP %d）；请检查地址、索引与代理可用性" % exc.code)
    except urllib.error.URLError as exc:
        raise LogError("无法连接 Kibana: %s" % mask_secrets(str(exc.reason), sensitive)[:160])
    except (TimeoutError, OSError):
        raise LogError("Kibana 连接中断或超时，请缩小查询范围或检查网络")
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise LogError("Kibana 返回非 JSON 内容，可能是登录页面或网关拦截")


def _get_field_caps(env_name: str, conf: Dict[str, Any], indices: str, use_cache: bool = True) -> Dict[str, Any]:
    key = (env_name, indices)
    now = time.time()
    if use_cache and key in _CAPS_CACHE:
        cached_at, cached_caps = _CAPS_CACHE[key]
        if now - cached_at < _CAPS_CACHE_TTL:
            return cached_caps
    result = _proxy_request(env_name, conf, indices, "_field_caps")
    caps = result.get("fields") or {}
    _CAPS_CACHE[key] = (now, caps)
    return caps


def parse_time(value: str, tz) -> datetime:
    try:
        moment = datetime.fromisoformat(str(value).strip().replace("Z", "+00:00"))
    except ValueError:
        raise ValueError("时间格式应为 YYYY-MM-DD HH:MM:SS 或带时区的 ISO 8601")
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=tz)
    return moment


def parse_duration_seconds(text: str) -> int:
    raw = str(text or "").strip().lower()
    if not raw:
        return 15 * 60
    # 支持复合写法如 4h15m 或基础写法 30m / 4h / 1d
    parts = re.findall(r"([1-9][0-9]*)(d|h|m)", raw)
    if not parts or "".join(a + b for a, b in parts) != raw:
        raise ValueError("时间窗格式应为 15m / 2h / 4h15m / 1d")
    unit = {"m": 60, "h": 3600, "d": 86400}
    total = sum(int(num) * unit[suffix] for num, suffix in parts)
    if total <= 0 or total > int(MAX_WINDOW.total_seconds()):
        raise ValueError("单次时间窗口必须大于 0 且不超过 7 天")
    return total


def _resolve_time_window(
    conf: Dict[str, Any],
    last: Optional[str] = None,
    start: Optional[str] = None,
    end: Optional[str] = None,
) -> Tuple[datetime, datetime]:
    tz = _get_tz(str(conf.get("timezone") or "Asia/Shanghai"))
    if bool(start) != bool(end):
        raise ValueError("start 与 end 必须一起提供")
    if start and end:
        if last is not None:
            raise ValueError("last 不能与 start/end 同时指定")
        start_dt, end_dt = parse_time(start, tz), parse_time(end, tz)
    else:
        seconds = parse_duration_seconds(last or "15m")
        end_dt = datetime.now(tz)
        start_dt = end_dt - timedelta(seconds=seconds)
    if not timedelta(0) < end_dt - start_dt <= MAX_WINDOW:
        raise ValueError("时间窗口必须大于 0 且不超过 7 天")
    return start_dt, end_dt


def _exact_filter(caps: Dict[str, Any], field: str, value: Any) -> Dict[str, Any]:
    for candidate in (field, field + ".keyword"):
        types = caps.get(candidate, {})
        if types and all(kind in ("keyword", "constant_keyword", "wildcard") for kind in types):
            return {"term": {candidate: str(value)}}
        if types and all(kind in ("integer", "long", "short", "byte") for kind in types):
            try:
                return {"term": {candidate: int(value)}}
            except ValueError:
                raise ValueError("字段 %s 需要整数" % field)
    raise ValueError("字段 %s 没有可精确匹配的 keyword 或整数映射" % field)


def _build_query_body(
    conf: Dict[str, Any],
    caps: Dict[str, Any],
    start: datetime,
    end: datetime,
    level: Optional[Sequence[str]] = None,
    keyword: Optional[Sequence[str]] = None,
    trace_id: Optional[str] = None,
    thread: Optional[str] = None,
    host: Optional[str] = None,
    code: Optional[str] = None,
    uri: Optional[str] = None,
    class_name: Optional[str] = None,
    filters: Optional[Sequence[str]] = None,
    limit: int = 100,
    offset: int = 0,
    order: str = "asc",
) -> Dict[str, Any]:
    if not 1 <= int(limit) <= MAX_LIMIT or int(offset) < 0 or int(offset) + int(limit) > MAX_RESULT_WINDOW:
        raise ValueError("limit 必须为 1-500，offset 非负，offset + limit 不超过 10000")
    if order not in ("asc", "desc"):
        raise ValueError("order 只能为 asc 或 desc")
    fields = conf["fields"]
    ts_field = fields["timestamp"]
    timestamp_types = caps.get(ts_field, {})
    if caps and (not timestamp_types or any(kind not in ("date", "date_nanos") for kind in timestamp_types)):
        raise ValueError("时间字段缺失或不是 date 映射，请检查 datasources.yaml")

    es_filters: List[Dict[str, Any]] = [
        {
            "range": {
                ts_field: {
                    "gte": start.astimezone(timezone.utc).isoformat(),
                    "lt": end.astimezone(timezone.utc).isoformat(),
                }
            }
        }
    ]
    exact_map = {
        "trace_id": trace_id,
        "thread": thread,
        "host": host,
        "code": code,
        "uri": uri,
    }
    for key, val in exact_map.items():
        if val is not None and str(val).strip():
            field = fields.get(key)
            if not field or field not in caps:
                raise ValueError("该索引未找到 %s 字段" % key)
            es_filters.append(_exact_filter(caps, field, str(val).strip()))

    levels = [level] if isinstance(level, str) else list(level or [])
    levels = [str(v).strip().upper() for v in levels if str(v).strip()]
    if levels:
        field = fields.get("level")
        if not field or field not in caps:
            raise ValueError("该索引没有 level 字段")
        es_filters.append(
            {
                "bool": {
                    "should": [{"match_phrase": {field: val}} for val in levels],
                    "minimum_should_match": 1,
                }
            }
        )

    keywords = [keyword] if isinstance(keyword, str) else list(keyword or [])
    for kw in keywords:
        kw_text = str(kw or "").strip()
        if not kw_text:
            continue
        search_fields = [fields[k] for k in ("message", "stack_trace") if fields.get(k) in caps]
        if not search_fields:
            raise ValueError("该索引没有 message/stack_trace 字段")
        es_filters.append({"multi_match": {"query": kw_text, "fields": search_fields, "type": "phrase"}})

    if class_name and str(class_name).strip():
        if "class" not in caps:
            raise ValueError("该索引没有 class 字段")
        es_filters.append({"match_phrase": {"class": str(class_name).strip()}})

    for expr in list(filters or []):
        field, sep, value = str(expr).partition("=")
        if not sep or not FIELD_NAME.fullmatch(field) or field not in caps:
            raise ValueError("filter 应为 现有字段名=值")
        es_filters.append(_exact_filter(caps, field, value))

    source_fields = list(
        dict.fromkeys(
            list(fields.values())
            + ["class", "host.name", "agent.name", "kubernetes.pod.name", "log.file.path"]
        )
    )
    return {
        "size": int(limit),
        "from": int(offset),
        "timeout": SEARCH_TIMEOUT,
        "track_total_hits": True,
        "_source": source_fields,
        "query": {"bool": {"filter": es_filters}},
        "sort": [{ts_field: {"order": order, "unmapped_type": "date"}}, {"_doc": order}],
    }


def _source_value(source: Dict[str, Any], field: str):
    if field in source:
        return source[field]
    value: Any = source
    for part in field.split("."):
        if not isinstance(value, dict):
            return None
        value = value.get(part)
    return value


def _format_result(
    result: Dict[str, Any],
    env_name: str,
    conf: Dict[str, Any],
    names: List[str],
    start: datetime,
    end: datetime,
    limit: int,
    offset: int,
    order: str,
) -> Dict[str, Any]:
    hits = result.get("hits", {})
    total = hits.get("total", {"value": 0, "relation": "eq"})
    if isinstance(total, int):
        total = {"value": total, "relation": "eq"}
    tz = _get_tz(str(conf.get("timezone") or "Asia/Shanghai"))
    rows = []
    for hit in hits.get("hits", []):
        source = hit.get("_source") or {}
        row: Dict[str, Any] = {"_index": hit.get("_index"), "_id": hit.get("_id")}
        row.update({key: _source_value(source, field) for key, field in conf["fields"].items()})
        if row.get("timestamp"):
            row["timestamp_local"] = parse_time(str(row["timestamp"]), timezone.utc).astimezone(tz).isoformat()
        if isinstance(row.get("level"), str):
            row["level"] = row["level"].strip()
        row["class"] = source.get("class")
        row["host"] = _source_value(source, "host.name")
        row["pod"] = _source_value(source, "kubernetes.pod.name")
        row["log_file"] = _source_value(source, "log.file.path")
        rows.append(row)
    shards = result.get("_shards") or {}
    partial = bool(result.get("timed_out") or shards.get("failed", 0))
    has_more = total["relation"] != "eq" or offset + len(rows) < total["value"]
    next_offset = offset + len(rows)
    return {
        "ok": not partial,
        "env": env_name,
        "partial": partial,
        "error": "查询超时或部分分片失败；结果不完整，请缩小窗口重查" if partial else None,
        "services": names,
        "timezone": conf.get("timezone", "Asia/Shanghai"),
        "from": start.isoformat(),
        "to": end.isoformat(),
        "to_exclusive": True,
        "took_ms": result.get("took"),
        "timed_out": bool(result.get("timed_out")),
        "shards": {key: shards.get(key) for key in ("total", "successful", "failed")},
        "total": total["value"],
        "total_relation": total["relation"],
        "count": len(rows),
        "limit": limit,
        "offset": offset,
        "order": order,
        "truncated": has_more or partial,
        "next_offset": next_offset if rows and has_more and next_offset + limit <= MAX_RESULT_WINDOW else None,
        "redacted": False,
        "rows": rows,
    }


# ---------- 公共 Python API ----------


def list_envs(env: Optional[str] = None) -> Dict[str, Any]:
    section = _load_logs_section()
    envs = section.get("envs") or {}
    if env is not None and env not in envs:
        raise ValueError("未知日志环境: %s，可选: %s" % (env, ", ".join(envs)))
    items = []
    for key in envs:
        if env is not None and key != env:
            continue
        env_name, conf = _resolve_env(section, key)
        auth, _ = _auth_headers(env_name)
        items.append(
            {
                "env": env_name,
                "desc": conf.get("desc"),
                "url": conf.get("url"),
                "timezone": conf.get("timezone", "Asia/Shanghai"),
                "service_count": len(conf.get("services") or {}),
                "auth_configured": bool(auth),
            }
        )
    return {"ok": True, "default": section.get("default"), "envs": items}


def list_services(env: Optional[str] = None) -> Dict[str, Any]:
    section = _load_logs_section()
    env_name, conf = _resolve_env(section, env)
    return {"ok": True, "env": env_name, "url": conf.get("url"), "services": dict(conf["services"])}


def get_fields(services: Sequence[str], env: Optional[str] = None) -> Dict[str, Any]:
    section = _load_logs_section()
    env_name, conf = _resolve_env(section, env)
    names, indices = _select_services(conf, services)
    caps = _get_field_caps(env_name, conf, indices, use_cache=False)
    return {
        "ok": True,
        "env": env_name,
        "services": names,
        "indices": indices,
        "fields": {
            field: {
                kind: {k: details.get(k) for k in ("searchable", "aggregatable")}
                for kind, details in types.items()
            }
            for field, types in sorted(caps.items())
        },
    }


def test_connection(env: Optional[str] = None) -> Dict[str, Any]:
    """真正探测一次 Kibana _field_caps，验证连通性与权限。"""
    started = time.monotonic()
    section = _load_logs_section()
    env_name, conf = _resolve_env(section, env)
    services = list(conf["services"].keys())
    probe_index = conf["services"][services[0]]
    caps = _get_field_caps(env_name, conf, probe_index, use_cache=False)
    latency_ms = max(1, int((time.monotonic() - started) * 1000))
    return {
        "ok": True,
        "env": env_name,
        "url": conf["url"],
        "latency_ms": latency_ms,
        "probe_service": services[0],
        "fields_discovered": len(caps),
        "services": services,
    }


def query_logs(
    services: Sequence[str],
    level: Optional[Sequence[str]] = None,
    keyword: Optional[Sequence[str]] = None,
    last: Optional[str] = None,
    start: Optional[str] = None,
    end: Optional[str] = None,
    trace_id: Optional[str] = None,
    thread: Optional[str] = None,
    host: Optional[str] = None,
    code: Optional[str] = None,
    uri: Optional[str] = None,
    class_name: Optional[str] = None,
    filters: Optional[Sequence[str]] = None,
    limit: int = 100,
    offset: int = 0,
    order: str = "asc",
    env: Optional[str] = None,
) -> Dict[str, Any]:
    section = _load_logs_section()
    env_name, conf = _resolve_env(section, env)
    names, indices = _select_services(conf, services)
    start_dt, end_dt = _resolve_time_window(conf, last=last, start=start, end=end)
    caps = _get_field_caps(env_name, conf, indices, use_cache=True)
    body = _build_query_body(
        conf=conf,
        caps=caps,
        start=start_dt,
        end=end_dt,
        level=level,
        keyword=keyword,
        trace_id=trace_id,
        thread=thread,
        host=host,
        code=code,
        uri=uri,
        class_name=class_name,
        filters=filters,
        limit=limit,
        offset=offset,
        order=order,
    )
    result = _proxy_request(env_name, conf, indices, "_search", body)
    return _format_result(result, env_name, conf, names, start_dt, end_dt, limit, offset, order)


def query_logs_sliced(
    services: Sequence[str],
    slice_minutes: int = 60,
    level: Optional[Sequence[str]] = None,
    keyword: Optional[Sequence[str]] = None,
    last: Optional[str] = None,
    start: Optional[str] = None,
    end: Optional[str] = None,
    trace_id: Optional[str] = None,
    thread: Optional[str] = None,
    host: Optional[str] = None,
    code: Optional[str] = None,
    uri: Optional[str] = None,
    class_name: Optional[str] = None,
    filters: Optional[Sequence[str]] = None,
    limit_per_slice: int = 500,
    order: str = "desc",
    env: Optional[str] = None,
) -> Dict[str, Any]:
    """把大时间窗按 slice_minutes 切片查询并去重合并，适配每 4 小时巡检防截断。"""
    step_min = int(slice_minutes or 0)
    if step_min < 5 or step_min > 1440:
        raise ValueError("slice_minutes 必须在 5 到 1440 分钟之间")
    section = _load_logs_section()
    env_name, conf = _resolve_env(section, env)
    names, indices = _select_services(conf, services)
    start_dt, end_dt = _resolve_time_window(conf, last=last, start=start, end=end)
    caps = _get_field_caps(env_name, conf, indices, use_cache=True)

    windows: List[Tuple[datetime, datetime]] = []
    cursor = start_dt
    step = timedelta(minutes=step_min)
    while cursor < end_dt:
        nxt = min(cursor + step, end_dt)
        windows.append((cursor, nxt))
        cursor = nxt
    if len(windows) > 48:
        raise ValueError("切片数超过上限 48，请增大 slice_minutes 或缩小时间窗")

    seen_ids = set()
    merged_rows: List[Dict[str, Any]] = []
    slice_summaries: List[Dict[str, Any]] = []
    total_hits = 0
    any_partial = False
    any_truncated = False
    errors: List[str] = []

    for win_start, win_end in windows:
        body = _build_query_body(
            conf=conf,
            caps=caps,
            start=win_start,
            end=win_end,
            level=level,
            keyword=keyword,
            trace_id=trace_id,
            thread=thread,
            host=host,
            code=code,
            uri=uri,
            class_name=class_name,
            filters=filters,
            limit=limit_per_slice,
            offset=0,
            order=order,
        )
        res = _proxy_request(env_name, conf, indices, "_search", body)
        part = _format_result(res, env_name, conf, names, win_start, win_end, limit_per_slice, 0, order)
        total_hits += int(part.get("total") or 0)
        if part.get("partial"):
            any_partial = True
            if part.get("error"):
                errors.append(str(part["error"]))
        if part.get("truncated"):
            any_truncated = True
        added = 0
        for row in part.get("rows") or []:
            doc_key = (row.get("_index"), row.get("_id"))
            if doc_key[1] and doc_key in seen_ids:
                continue
            if doc_key[1]:
                seen_ids.add(doc_key)
            merged_rows.append(row)
            added += 1
        slice_summaries.append(
            {
                "from": win_start.isoformat(),
                "to": win_end.isoformat(),
                "total": part.get("total") or 0,
                "count": added,
                "truncated": bool(part.get("truncated")),
                "partial": bool(part.get("partial")),
            }
        )

    merged_rows.sort(
        key=lambda r: str(r.get("timestamp") or r.get("time") or ""),
        reverse=(order == "desc"),
    )
    return {
        "ok": not any_partial,
        "env": env_name,
        "partial": any_partial,
        "error": "；".join(dict.fromkeys(errors)) if errors else None,
        "services": names,
        "timezone": conf.get("timezone", "Asia/Shanghai"),
        "from": start_dt.isoformat(),
        "to": end_dt.isoformat(),
        "to_exclusive": True,
        "slice_minutes": step_min,
        "slice_count": len(slice_summaries),
        "slices": slice_summaries,
        "total": total_hits,
        "count": len(merged_rows),
        "limit_per_slice": limit_per_slice,
        "order": order,
        "truncated": any_truncated or any_partial,
        "redacted": False,
        "rows": merged_rows,
    }


# ---------- CLI ----------


def _emit(payload: Dict[str, Any], code: int = 0) -> int:
    print(json.dumps(payload, ensure_ascii=False, indent=2, default=str))
    return code


def _make_parser() -> _Parser:
    parser = _Parser(prog="log_query.py", description="智诊 Kibana 只读日志查询脚本")
    sub = parser.add_subparsers(dest="command", required=True, parser_class=_Parser)
    for cmd, desc in (
        ("env", "列出日志环境"),
        ("services", "列出服务索引"),
        ("test", "探测 Kibana 连通性与延迟"),
        ("fields", "查看字段映射"),
        ("query", "查询日志"),
    ):
        child = sub.add_parser(cmd, help=desc)
        child.add_argument("-e", "--env", default=None)
        if cmd in ("fields", "query"):
            child.add_argument("-s", "--service", action="append", default=[], help="服务名，可逗号分隔，或 all")
        if cmd == "query":
            child.add_argument("--from", dest="start", default=None, help="起始时间（包含）")
            child.add_argument("--to", dest="end", default=None, help="结束时间（不包含）")
            child.add_argument("--last", default=None, help="最近窗口，如 30m / 4h15m / 1d")
            child.add_argument("--slice-minutes", type=int, default=0, help="按分钟分片查询，如 60")
            child.add_argument("--keyword", action="append", default=[], help="短语关键词，多个 AND")
            child.add_argument(
                "--level",
                action="append",
                choices=["TRACE", "DEBUG", "INFO", "WARN", "ERROR", "FATAL"],
                help="日志级别，多个 OR",
            )
            for flag in ("trace-id", "thread", "host", "code", "uri"):
                child.add_argument("--" + flag, default=None)
            child.add_argument("--class", dest="class_name", default=None)
            child.add_argument("--filter", dest="filters", action="append", default=[])
            child.add_argument("-l", "--limit", type=int, default=100)
            child.add_argument("--offset", type=int, default=0)
            child.add_argument("--order", choices=["asc", "desc"], default="asc")
    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    try:
        opts = _make_parser().parse_args(argv)
        if opts.command == "env":
            return _emit(list_envs(opts.env))
        if opts.command == "services":
            return _emit(list_services(opts.env))
        if opts.command == "test":
            return _emit(test_connection(opts.env))
        if opts.command == "fields":
            return _emit(get_fields(opts.service, env=opts.env))
        if opts.command == "query":
            if opts.slice_minutes and opts.slice_minutes > 0:
                payload = query_logs_sliced(
                    services=opts.service,
                    slice_minutes=opts.slice_minutes,
                    level=opts.level,
                    keyword=opts.keyword,
                    last=opts.last,
                    start=opts.start,
                    end=opts.end,
                    trace_id=opts.trace_id,
                    thread=opts.thread,
                    host=opts.host,
                    code=opts.code,
                    uri=opts.uri,
                    class_name=opts.class_name,
                    filters=opts.filters,
                    limit_per_slice=opts.limit,
                    order=opts.order,
                    env=opts.env,
                )
            else:
                payload = query_logs(
                    services=opts.service,
                    level=opts.level,
                    keyword=opts.keyword,
                    last=opts.last,
                    start=opts.start,
                    end=opts.end,
                    trace_id=opts.trace_id,
                    thread=opts.thread,
                    host=opts.host,
                    code=opts.code,
                    uri=opts.uri,
                    class_name=opts.class_name,
                    filters=opts.filters,
                    limit=opts.limit,
                    offset=opts.offset,
                    order=opts.order,
                    env=opts.env,
                )
            return _emit(payload, 0 if payload.get("ok") else 1)
        return _emit({"ok": False, "error": "未知命令"}, 2)
    except ValueError as exc:
        return _emit({"ok": False, "error": "参数或配置错误: %s" % exc}, 2)
    except (LogError, ConfigError) as exc:
        return _emit({"ok": False, "error": str(exc)}, 1)
    except Exception as exc:  # noqa: BLE001
        return _emit({"ok": False, "error": "日志查询异常 (%s)" % type(exc).__name__}, 1)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
