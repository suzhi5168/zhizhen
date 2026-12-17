"""日志告警平台统一接口：告警总览、日志检索、告警规则、通知记录、系统设置。"""

import asyncio
import base64
import hashlib
import hmac
import json
import re
import statistics
import time
import urllib.parse
import urllib.request
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel

from . import alert_lifecycle
from .archive import db as archive_db
from .archive import query as archive_query
from .config import settings
from .patrol import engine as patrol_engine
from .patrol import log_patrol, notify as patrol_notify, rule_patrol
from .patrol import runtime as patrol_runtime
from .patrol import scheduler as patrol_scheduler
from .patrol import severity as patrol_severity
from .patrol.state import PatrolState
from .patrol.util import BEIJING, atomic_write_json, iso_to_ts, now_dt, now_iso, read_json, ts_to_iso
from .redact import redact, redact_obj
from .tools import code as code_tool
from .tools.skills import db_readonly as db_skill, log_query as log_skill, repo_sync as repo_skill

router = APIRouter(prefix="/api/platform", tags=["platform"])

PLATFORM_DIR = settings.data_dir / "platform"
ALERT_STATES_PATH = PLATFORM_DIR / "alert_states.json"
ALERT_RULES_PATH = PLATFORM_DIR / "alert_rules.json"
RULE_OVERRIDES_PATH = PLATFORM_DIR / "rule_overrides.json"
CHANNELS_PATH = PLATFORM_DIR / "channels.json"
NOTIFICATIONS_PATH = PLATFORM_DIR / "notifications.json"
GENERAL_SETTINGS_PATH = PLATFORM_DIR / "general_settings.json"

LEVEL_RANK = {"紧急": 0, "严重": 1, "警告": 2, "提示": 3}
RISK_RANK = {"高风险": 0, "中风险": 1, "证据不足": 2, "待评估": 3, "评估中": 4, "低风险": 5}
KNOWN_SERVICES = (
    "user",
    "goods",
    "article",
    "product",
    "cookbook",
    "ai",
    "service",
    "gateway",
    "roki_aio_goods",
)

_HTTP_URI_RE = re.compile(
    r"(?:uri[:=\s]+|path=|(?:GET|POST|PUT|DELETE|PATCH)\s+\"?)(https?://[^\s\"']+|/[a-zA-Z0-9._/\-?=&%]+)",
    re.IGNORECASE,
)
_LOG_LEVEL_RE = re.compile(r"\b(ERROR|WARN|WARNING|INFO|DEBUG)\b", re.IGNORECASE)


# ---------- Pydantic 请求体 ----------


class AlertStatusReq(BaseModel):
    status: str  # 待处理 | 已恢复 | 已静默
    reason: str = ""


class AlertClaimReq(BaseModel):
    assignee: str = "值班运维"


class AlertNotifyReq(BaseModel):
    channel_id: Optional[str] = None


class AlertReplyReq(BaseModel):
    text: str


class RulePayload(BaseModel):
    name: str
    service: str = "全部服务"
    log_level: str = "ERROR"
    severity: str = "严重"
    keyword: str = ""
    window_min: int = 5
    threshold: int = 10
    channel_id: str = ""
    enabled: bool = True
    description: str = ""


class ChannelPayload(BaseModel):
    name: str
    type: str = "企业微信"  # 企业微信 | 钉钉 | Webhook | 邮件
    webhook_url: Optional[str] = None
    secret: Optional[str] = None
    email: Optional[str] = None
    enabled: bool = True


class GeneralSettingsPayload(BaseModel):
    env_label: Optional[str] = None
    patrol_enabled: Optional[bool] = None
    patrol_schedule_mode: Optional[str] = None
    patrol_interval_min: Optional[int] = None
    patrol_rule_interval_min: Optional[int] = None
    patrol_log_window: Optional[str] = None
    patrol_log_slice_min: Optional[int] = None
    patrol_auto_case: Optional[bool] = None
    patrol_auto_sync_repos: Optional[bool] = None
    monitored_services: Optional[List[str]] = None
    notify_cooldown_hours: Optional[int] = None
    notify_on_conclusion: Optional[bool] = None
    notify_rule_hits: Optional[bool] = None
    realtime_refresh_sec: Optional[int] = None


# ---------- 公共工具 ----------


def _pfile(name: str) -> Path:
    return settings.data_dir / "platform" / name


def _env_label(env_code: str) -> str:
    custom = read_json(_pfile("general_settings.json"), {})
    if isinstance(custom, dict) and custom.get("env_label"):
        return str(custom["env_label"])
    mapping = {
        "prod": "生产环境",
        "production": "生产环境",
        "pre": "预发环境",
        "staging": "预发环境",
        "test": "测试环境",
        "dev": "开发环境",
    }
    return mapping.get((env_code or "prod").lower(), env_code or "生产环境")


def _mask_secret(value: str) -> str:
    text = (value or "").strip()
    if not text:
        return ""
    return "•" * 24


def _relative_time(iso_text: str) -> str:
    ts = iso_to_ts(iso_text)
    if not ts:
        return "未知时间"
    diff = max(0, int(time.time() - ts))
    if diff < 60:
        return "刚刚"
    if diff < 3600:
        return "%d 分钟前" % (diff // 60)
    if diff < 86400:
        return "%d 小时前" % (diff // 3600)
    return "%d 天前" % (diff // 86400)


def _format_hms(iso_text: str) -> str:
    ts = iso_to_ts(iso_text)
    if not ts:
        return "—"
    return datetime.fromtimestamp(ts, BEIJING).strftime("%H:%M:%S")


def _format_hms_ms(iso_text: str) -> str:
    if not iso_text:
        return "—"
    match = re.search(r"(\d{2}:\d{2}:\d{2}(?:\.\d{1,3})?)", str(iso_text))
    if match:
        val = match.group(1)
        if "." in val:
            head, ms = val.split(".", 1)
            return "%s.%s" % (head, ms.ljust(3, "0")[:3])
        return "%s.000" % val
    ts = iso_to_ts(iso_text)
    if not ts:
        return "—"
    return datetime.fromtimestamp(ts, BEIJING).strftime("%H:%M:%S.000")


def _format_hm(iso_text: str) -> str:
    ts = iso_to_ts(iso_text)
    if not ts:
        return "—"
    return datetime.fromtimestamp(ts, BEIJING).strftime("%H:%M")


def _format_md_hms(iso_text: str) -> str:
    ts = iso_to_ts(iso_text)
    if not ts:
        return "—"
    return datetime.fromtimestamp(ts, BEIJING).strftime("%m-%d %H:%M:%S")


def _format_duration_zh(seconds: Optional[float]) -> str:
    if seconds is None or seconds <= 0:
        return "—"
    sec = int(round(float(seconds)))
    if sec < 60:
        return "%d 秒" % sec
    mins, rem = divmod(sec, 60)
    if mins < 60:
        return "%d 分 %02d 秒" % (mins, rem)
    hrs, mins = divmod(mins, 60)
    return "%d 小时 %d 分" % (hrs, mins)


def _map_level(incident: Dict[str, Any]) -> str:
    return patrol_severity.map_base_level(
        incident.get("severity"),
        kind=str(incident.get("kind") or "log"),
        actionable=incident.get("actionable"),
        count=int(incident.get("count") or 0),
    )


def _display_title(incident: Dict[str, Any]) -> str:
    ai_reason = str(incident.get("ai_reason") or "").strip()
    raw_title = str(incident.get("title") or incident.get("signature") or "未命名告警").strip()
    if incident.get("kind") == "rule":
        return raw_title
    service = str(incident.get("service") or "").strip()
    cleaned = raw_title
    if service and cleaned.lower().startswith(service.lower() + " "):
        cleaned = cleaned[len(service) + 1 :].strip()
    # 如果有中文冒号后的清晰描述优先展示
    if ": " in cleaned:
        left, right = cleaned.split(": ", 1)
        right = right.strip()
        if any("\u4e00" <= ch <= "\u9fff" for ch in right) and len(right) >= 4:
            return right[:64]
    if ai_reason and len(ai_reason) <= 36:
        return ai_reason
    return cleaned[:64] or raw_title[:64]


def _extract_request_path(content: str, stack: str = "", logger_name: str = "") -> str:
    for text in (content or "", stack or ""):
        match = _HTTP_URI_RE.search(text)
        if match:
            uri = match.group(1)
            if uri.startswith("http"):
                try:
                    parsed = urllib.parse.urlparse(uri)
                    uri = parsed.path + (("?" + parsed.query) if parsed.query else "")
                except Exception:  # noqa: BLE001
                    pass
            return uri[:140]
    if logger_name:
        return logger_name[:140]
    return "—"


# ---------- 告警状态持久化 ----------


def _load_alert_states() -> Dict[str, Dict[str, Any]]:
    data = read_json(_pfile("alert_states.json"), {})
    return data if isinstance(data, dict) else {}


def _save_alert_states(states: Dict[str, Dict[str, Any]]) -> None:
    atomic_write_json(_pfile("alert_states.json"), states)


def _append_human_action(signature: str, actor: str, label: str, result: str = "", tone: str = "green") -> None:
    if not signature:
        return
    states = _load_alert_states()
    current = dict(states.get(signature) or {})
    actions = list(current.get("actions") or [])
    actions.append(
        {
            "at": now_iso(),
            "actor": redact(actor or "值班运维")[:40],
            "label": redact(label)[:100],
            "result": redact(result)[:200],
            "tone": tone,
        }
    )
    current["actions"] = actions[-30:]
    states[signature] = current
    _save_alert_states(states)


# ---------- 通知渠道持久化与发送 ----------


def _default_channels() -> List[Dict[str, Any]]:
    channels = []
    if settings.dingtalk_webhook:
        channels.append(
            {
                "id": "ch-dingtalk-env",
                "name": "运维值班群",
                "type": "钉钉",
                "webhook_url": settings.dingtalk_webhook,
                "secret": settings.dingtalk_secret or "",
                "email": "",
                "enabled": True,
                "last_test_ok": None,
                "last_test_at": None,
                "last_test_msg": "",
            }
        )
    else:
        channels.append(
            {
                "id": "ch-wecom-ops",
                "name": "运维值班群",
                "type": "企业微信",
                "webhook_url": "",
                "secret": "",
                "email": "",
                "enabled": True,
                "last_test_ok": None,
                "last_test_at": None,
                "last_test_msg": "",
            }
        )
    channels.extend(
        [
            {
                "id": "ch-email-ops",
                "name": "运维邮件",
                "type": "邮件",
                "webhook_url": "",
                "secret": "",
                "email": "",
                "enabled": True,
                "last_test_ok": None,
                "last_test_at": None,
                "last_test_msg": "",
            },
            {
                "id": "ch-webhook-fwd",
                "name": "告警转发",
                "type": "Webhook",
                "webhook_url": "",
                "secret": "",
                "email": "",
                "enabled": False,
                "last_test_ok": None,
                "last_test_at": None,
                "last_test_msg": "",
            },
        ]
    )
    return channels


def load_channels() -> List[Dict[str, Any]]:
    data = read_json(_pfile("channels.json"), None)
    if isinstance(data, list) and data:
        return data
    channels = _default_channels()
    atomic_write_json(_pfile("channels.json"), channels)
    return channels


def save_channels(channels: List[Dict[str, Any]]) -> None:
    atomic_write_json(_pfile("channels.json"), channels)


def _public_channel(item: Dict[str, Any]) -> Dict[str, Any]:
    url = str(item.get("webhook_url") or "")
    secret = str(item.get("secret") or "")
    return {
        "id": item.get("id") or "",
        "name": item.get("name") or "",
        "type": item.get("type") or "企业微信",
        "has_webhook": bool(url),
        "webhook_masked": _mask_secret(url) if url else "",
        "has_secret": bool(secret),
        "email": item.get("email") or "",
        "enabled": bool(item.get("enabled")),
        "last_test_ok": item.get("last_test_ok"),
        "last_test_at": item.get("last_test_at"),
        "last_test_msg": item.get("last_test_msg") or "",
    }


def load_notifications() -> List[Dict[str, Any]]:
    data = read_json(_pfile("notifications.json"), [])
    return data if isinstance(data, list) else []


def record_notification(
    alert_title: str,
    service: str,
    severity: str,
    channel_type: str,
    recipient: str,
    status: str,
    latency_ms: int = 0,
    trigger_time: str = "",
    preview_text: str = "",
    error: str = "",
    channel_id: str = "",
    signature: str = "",
    case_id: str = "",
    trigger_source: str = "",
) -> Dict[str, Any]:
    now = now_iso()
    items = load_notifications()
    record_id = "ntf-%d-%s" % (
        int(time.time() * 1000),
        hashlib.sha1(("%s|%s|%s" % (alert_title, recipient, now)).encode("utf-8")).hexdigest()[:6],
    )
    inferred_source = trigger_source or ("渠道测试" if service == "alert-platform" else "自动巡检告警")
    entry = {
        "id": record_id,
        "sent_at": now,
        "time_hms": _format_hms(now),
        "alert_title": redact(alert_title)[:120],
        "service": redact(service or "—"),
        "severity": severity if severity in ("紧急", "严重", "警告", "提示") else "警告",
        "channel_id": channel_id,
        "channel_type": channel_type or "Webhook",
        "recipient": redact(recipient or "默认接收方"),
        "status": status if status in ("已发送", "发送失败", "待发送") else "已发送",
        "latency_ms": max(0, int(latency_ms or 0)),
        "trigger_time": trigger_time or _format_hms(now),
        "preview_text": redact(preview_text or "")[:1000],
        "error": redact(error or "")[:300],
        "signature": str(signature or ""),
        "case_id": str(case_id or ""),
        "trigger_source": redact(inferred_source)[:40],
    }
    items.insert(0, entry)
    items = items[:500]
    atomic_write_json(_pfile("notifications.json"), items)
    return entry


def _sign_dingtalk_url(url: str, secret: str) -> str:
    if not secret:
        return url
    timestamp = str(int(time.time() * 1000))
    string_to_sign = "%s\n%s" % (timestamp, secret)
    digest = hmac.new(
        secret.encode("utf-8"), string_to_sign.encode("utf-8"), digestmod=hashlib.sha256
    ).digest()
    sign = urllib.parse.quote_plus(base64.b64encode(digest))
    joiner = "&" if "?" in url else "?"
    return "%s%stimestamp=%s&sign=%s" % (url, joiner, timestamp, sign)


def send_via_channel(
    channel: Dict[str, Any],
    alert_title: str,
    service: str,
    severity: str,
    trigger_time: str = "",
    detail_text: str = "",
    signature: str = "",
    case_id: str = "",
    trigger_source: str = "",
) -> Dict[str, Any]:
    """真正向配置的 Webhook/企业微信/钉钉渠道发送消息并记录通知流水。"""
    ch_type = str(channel.get("type") or "企业微信")
    recipient = str(channel.get("name") or ch_type)
    ch_id = str(channel.get("id") or "")
    trigger_str = trigger_time or _format_hms(now_iso())

    if ch_type == "邮件":
        return {
            "ok": False,
            "developing": True,
            "message": "邮件发送功能开发中",
            "latency_ms": 0,
        }

    url = str(channel.get("webhook_url") or "").strip()
    if not url:
        return {
            "ok": False,
            "developing": False,
            "message": "请先配置 Webhook 地址",
            "latency_ms": 0,
        }
    if not re.match(r"^https?://", url, re.IGNORECASE):
        return {
            "ok": False,
            "developing": False,
            "message": "Webhook 地址必须以 http:// 或 https:// 开头",
            "latency_ms": 0,
        }

    markdown_body = "\n".join(
        filter(
            None,
            [
                "### 【%s】%s" % (severity, redact(alert_title)),
                "- 服务：%s" % (service or "—"),
                "- 触发时间：%s" % trigger_str,
                ("- 说明：%s" % redact(detail_text)[:400]) if detail_text else "",
            ],
        )
    )
    if ch_type == "企业微信":
        payload = {"msgtype": "markdown", "markdown": {"content": markdown_body}}
        target_url = url
    elif ch_type == "钉钉":
        payload = {
            "msgtype": "markdown",
            "markdown": {"title": redact(alert_title)[:80], "text": markdown_body},
        }
        target_url = _sign_dingtalk_url(url, str(channel.get("secret") or ""))
    else:
        payload = {
            "title": redact(alert_title),
            "severity": severity,
            "service": service,
            "trigger_time": trigger_str,
            "content": markdown_body,
        }
        target_url = url

    start = time.monotonic()
    ok = False
    error_msg = ""
    try:
        req = urllib.request.Request(
            target_url,
            data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=8) as resp:
            status_code = getattr(resp, "status", 200)
            body = resp.read().decode("utf-8", errors="ignore")
        if 200 <= status_code < 300:
            try:
                parsed = json.loads(body) if body else {}
            except Exception:  # noqa: BLE001
                parsed = {}
            if isinstance(parsed, dict) and parsed.get("errcode") not in (0, None):
                error_msg = str(parsed.get("errmsg") or body)[:200]
            else:
                ok = True
        else:
            error_msg = "HTTP %s" % status_code
    except Exception as exc:  # noqa: BLE001
        error_msg = redact(str(exc))[:240]

    latency_ms = max(1, int((time.monotonic() - start) * 1000))
    record = record_notification(
        alert_title=alert_title,
        service=service,
        severity=severity,
        channel_type=ch_type,
        recipient=recipient,
        status="已发送" if ok else "发送失败",
        latency_ms=latency_ms,
        trigger_time=trigger_str,
        preview_text=detail_text,
        error=error_msg,
        channel_id=ch_id,
        signature=signature,
        case_id=case_id,
        trigger_source=trigger_source,
    )
    return {
        "ok": ok,
        "developing": False,
        "message": "发送成功" if ok else ("发送失败：%s" % (error_msg or "请求异常")),
        "latency_ms": latency_ms,
        "record": record,
    }


def enabled_webhook_channels() -> List[Dict[str, Any]]:
    return [
        ch
        for ch in load_channels()
        if ch.get("enabled") and ch.get("type") != "邮件" and (ch.get("webhook_url") or "").strip()
    ]


# ---------- 告警规则持久化与合并 ----------


def _default_log_rules() -> List[Dict[str, Any]]:
    return [
        {
            "id": "log-goods-invoice",
            "kind": "log",
            "name": "商品开票接口异常",
            "service": "goods",
            "log_level": "ERROR",
            "severity": "严重",
            "keyword": "开票",
            "window_min": 5,
            "threshold": 3,
            "channel_id": "ch-wecom-ops",
            "enabled": True,
            "description": "监控商品服务开票申请失败异常日志",
            "updated_at": now_iso(),
        },
        {
            "id": "log-gateway-exception",
            "kind": "log",
            "name": "网关 5xx 与请求异常波动",
            "service": "gateway",
            "log_level": "ERROR",
            "severity": "警告",
            "keyword": "UnsupportedOperationException",
            "window_min": 5,
            "threshold": 10,
            "channel_id": "ch-wecom-ops",
            "enabled": False,
            "description": "监控网关层未预期异常与 5xx 波动",
            "updated_at": now_iso(),
        },
    ]


def _load_custom_rules() -> List[Dict[str, Any]]:
    data = read_json(_pfile("alert_rules.json"), None)
    if isinstance(data, list):
        return data
    defaults = _default_log_rules()
    atomic_write_json(_pfile("alert_rules.json"), defaults)
    return defaults


def _save_custom_rules(rules: List[Dict[str, Any]]) -> None:
    atomic_write_json(_pfile("alert_rules.json"), rules)


def _load_rule_overrides() -> Dict[str, Dict[str, Any]]:
    data = read_json(_pfile("rule_overrides.json"), {})
    return data if isinstance(data, dict) else {}


def _save_rule_overrides(overrides: Dict[str, Dict[str, Any]]) -> None:
    atomic_write_json(_pfile("rule_overrides.json"), overrides)


def _build_rule_ai_workflow(
    kind: str,
    severity_val: str,
    enabled: bool,
    channel_label: str,
    channel_ready: bool,
) -> Dict[str, Any]:
    """根据当前运行端实际策略，描述规则触发后 AI 深度排查、通知与人工介入条件。"""
    auto_case_on = bool(settings.patrol_auto_case)
    cooldown_h = int(getattr(settings, "notify_cooldown_hours", 6) or 6)
    notify_concl = bool(getattr(settings, "notify_on_conclusion", True))
    notify_rule_hits = bool(getattr(settings, "notify_rule_hits", True))
    will_deep = enabled and auto_case_on and severity_val != "忽略"
    will_notify = enabled and channel_ready and (
        severity_val in ("严重", "紧急") or (kind == "sql" and notify_rule_hits)
    )

    if not enabled:
        deep_text = "规则已停用，不会自动触发 AI 深度排查。"
        notify_text = "规则已停用，不会自动发送通知。"
        badges = ["已停用"]
    else:
        if will_deep:
            deep_text = (
                "新类型命中即安排深度排查。规则等级为「%s」。系统失败最多补查 %d 次。"
                "重复触发按新证据、影响变化和恢复后的复发处理。"
                % (severity_val, int(settings.alert_auto_max_retries))
            )
        elif not auto_case_on:
            deep_text = "全局自动排查开关已关闭，仅做巡检归并与 AI 初筛；可在详情页点击「深度排查一次」手动排查。"
        else:
            deep_text = "这条规则设为忽略。命中后只留档，可在详情页人工触发排查。"

        if will_notify:
            notify_text = (
                "触发后经「%s」自动发送告警（同签名 %d 小时限频）%s。"
                % (
                    channel_label,
                    cooldown_h,
                    "，AI 排查完成后追加结论通知" if notify_concl else "",
                )
            )
        elif not channel_ready:
            notify_text = "当前未配置有效 Webhook 渠道（%s），仅在工作台记录，不会实际外发。" % channel_label
        else:
            notify_text = "级别为「%s」默认不自动外发通知；高频升级至「严重/紧急」后按渠道策略自动发送。" % severity_val

        badges = [
            "首次自动深度排查" if will_deep else "AI 初筛/升级后排查",
            "自动通知" if will_notify else ("渠道未配" if not channel_ready else "仅静默记录"),
            "高频自动升级",
        ]

    human_text = "当 AI 排查失败、证据不足、等待人工补充信息、通知发送失败，或事件处于严重/紧急/高风险待处理时，进入「待人工介入」队列。"
    return {
        "auto_deep_investigate": will_deep,
        "auto_notify": will_notify,
        "badges": badges,
        "deep_investigate_when": deep_text,
        "notify_when": notify_text,
        "human_intervene_when": human_text,
    }


def _channel_label(channel_id: str, channels_by_id: Dict[str, Dict[str, Any]]) -> str:
    ch = channels_by_id.get(channel_id)
    if not ch and channels_by_id:
        ch = next(iter(channels_by_id.values()))
    if not ch:
        return "未配置渠道"
    return "%s · %s" % (ch.get("type") or "渠道", ch.get("name") or "")


def _collect_all_rules(state: Optional[PatrolState] = None) -> List[Dict[str, Any]]:
    state = state or PatrolState()
    channels = load_channels()
    channels_by_id = {ch["id"]: ch for ch in channels if ch.get("id")}
    default_ch_id = channels[0]["id"] if channels else ""
    overrides = _load_rule_overrides()

    # 识别活跃告警用于判断规则当前触发状态（待处理 / 已恢复）
    active_incidents = _classify_incidents(state, hours=24)["items"]
    active_by_sig = {item["signature"]: item for item in active_incidents if item["status"] == "待处理"}
    active_log_items = [item for item in active_incidents if item["status"] == "待处理" and item["kind"] == "log"]

    result = []

    def _channel_ready(cid: str) -> bool:
        ch = channels_by_id.get(cid)
        if ch and ch.get("enabled") and ch.get("type") != "邮件" and (ch.get("webhook_url") or "").strip():
            return True
        return bool(patrol_notify.configured())

    # 1. 自定义/日志规则优先展示
    for rule in _load_custom_rules():
        rule_id = str(rule.get("id") or "")
        enabled = bool(rule.get("enabled", True))
        service = str(rule.get("service") or "全部服务")
        keyword = str(rule.get("keyword") or "").strip().lower()
        triggered = False
        if enabled:
            for inc in active_log_items:
                if service and service != "全部服务" and inc.get("service") != service:
                    continue
                hay = ((inc.get("title") or "") + " " + (inc.get("sample") or "")).lower()
                if not keyword or keyword in hay:
                    triggered = True
                    break
        alert_status = "已停用" if not enabled else ("待处理" if triggered else "已恢复")
        ch_id = str(rule.get("channel_id") or default_ch_id)
        if ch_id not in channels_by_id:
            ch_id = default_ch_id
        sev = rule.get("severity") if rule.get("severity") in ("严重", "警告", "提示") else "严重"
        ch_label = _channel_label(ch_id, channels_by_id)
        result.append(
            {
                "id": rule_id,
                "kind": "log",
                "name": str(rule.get("name") or rule_id),
                "service": service,
                "log_level": str(rule.get("log_level") or "ERROR"),
                "severity": sev,
                "keyword": str(rule.get("keyword") or ""),
                "window_min": max(1, int(rule.get("window_min") or 5)),
                "threshold": max(1, int(rule.get("threshold") or 10)),
                "channel_id": ch_id,
                "channel_label": ch_label,
                "enabled": enabled,
                "alert_status": alert_status,
                "description": str(rule.get("description") or ""),
                "deletable": True,
                "updated_at": rule.get("updated_at") or "",
                "ai_workflow": _build_rule_ai_workflow("log", sev, enabled, ch_label, _channel_ready(ch_id)),
            }
        )

    # 2. 对账巡检规则（来自 patrol_rules.json + overrides）
    for raw in rule_patrol.load_rules():
        rule_id = str(raw.get("id") or "")
        sig = "rule:%s" % rule_id
        ov = overrides.get(rule_id) or {}
        muted = state.is_muted(sig)
        enabled = ov.get("enabled") if "enabled" in ov else (not muted)
        sev = ov.get("severity") or raw.get("severity") or "严重"
        if sev == "一般":
            sev = "警告"
        elif sev not in ("严重", "警告", "提示"):
            sev = "提示"
        keywords = raw.get("keywords") or []
        default_kw = " ".join(str(k) for k in keywords[:3]) if isinstance(keywords, list) else ""
        ch_id = str(ov.get("channel_id") or default_ch_id)
        if ch_id not in channels_by_id:
            ch_id = default_ch_id
        triggered = enabled and (sig in active_by_sig)
        alert_status = "已停用" if not enabled else ("待处理" if triggered else "已恢复")
        ch_label = _channel_label(ch_id, channels_by_id)
        result.append(
            {
                "id": rule_id,
                "kind": "sql",
                "name": str(ov.get("name") or raw.get("name") or rule_id),
                "service": str(ov.get("service") or raw.get("db") or "roki_aio_goods"),
                "log_level": str(ov.get("log_level") or "SQL对账"),
                "severity": sev,
                "keyword": str(ov.get("keyword") if "keyword" in ov else default_kw),
                "window_min": max(1, int(ov.get("window_min") or raw.get("interval_min") or 60)),
                "threshold": max(1, int(ov.get("threshold") if "threshold" in ov else (int(raw.get("threshold") or 0) + 1))),
                "channel_id": ch_id,
                "channel_label": ch_label,
                "enabled": bool(enabled),
                "alert_status": alert_status,
                "description": str(ov.get("description") or raw.get("description") or ""),
                "deletable": False,
                "updated_at": ov.get("updated_at") or "",
                "ai_workflow": _build_rule_ai_workflow("sql", sev, bool(enabled), ch_label, _channel_ready(ch_id)),
            }
        )

    return result


# ---------- 案卷、风险评估、证据与通知链路解析 ----------

_STAGE_LABELS = (
    ("triage", "分诊"),
    ("evidence", "并行取证"),
    ("rca", "根因分析"),
    ("verify", "假设验证"),
    ("report", "生成报告"),
    ("memory", "知识沉淀"),
)

_AGENT_KIND_MAP = {
    "logs": ("log", "日志"),
    "code": ("code", "代码"),
    "db": ("db", "数据库"),
    "knowledge": ("knowledge", "知识库"),
}

_DATE_RANGE_RE = re.compile(
    r"(\d{4}-\d{2}-\d{2})[ T](\d{2}:\d{2}(?::\d{2})?)\s*[~\-—至到]+\s*(?:(\d{4}-\d{2}-\d{2})[ T])?(\d{2}:\d{2}(?::\d{2})?)"
)
_FULL_DT_RE = re.compile(r"(\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}:\d{2}(?:\.\d{1,3})?)")
_CODE_PATH_RE = re.compile(
    r"((?:[A-Za-z0-9_.\-/]+/)?[A-Za-z0-9_.\-]+\.(?:java|py|js|ts|vue|xml|yml|yaml|sql|wxml|wxss|less))(?::(\d+(?:[-,]\d+)*))?"
)


def _load_case_file(case_id: Optional[str]) -> Optional[Dict[str, Any]]:
    if not case_id:
        return None
    # 1. 优先读运行中内存里的最新案卷（支持排查中实时状态与阶段进度）
    if patrol_runtime.store is not None:
        live = patrol_runtime.store.get(case_id)
        if live is not None:
            try:
                return live.to_dict()
            except Exception:  # noqa: BLE001
                pass
    # 2. 演示模式读 demo/cases.json
    if settings.demo_mode:
        demo_cases = read_json(settings.demo_dir / "cases.json", [])
        if isinstance(demo_cases, list):
            for c in demo_cases:
                if isinstance(c, dict) and c.get("id") == case_id:
                    return c
    # 3. 磁盘案卷 JSON
    path = settings.cases_dir / ("%s.json" % case_id)
    if path.exists():
        data = read_json(path, None)
        if isinstance(data, dict):
            return data
    # 4. SQLite 归档库兜底
    conn = archive_db.read_conn()
    if conn is not None:
        try:
            row = conn.execute("SELECT raw_json FROM cases WHERE id = ?", (case_id,)).fetchone()
            if row and row["raw_json"]:
                parsed = json.loads(row["raw_json"])
                if isinstance(parsed, dict):
                    return parsed
        except Exception:  # noqa: BLE001
            pass
        finally:
            conn.close()
    return None


def _case_timing(case_data: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """基于案卷真实事件时间戳计算起止时间与耗时；不编造耗时。"""
    if not isinstance(case_data, dict):
        return {
            "started_ts": 0.0,
            "finished_ts": 0.0,
            "duration_sec": None,
            "started_iso": "",
            "finished_iso": "",
        }
    events = [e for e in (case_data.get("events") or []) if isinstance(e, dict)]
    ts_list = [float(e["ts"]) for e in events if isinstance(e.get("ts"), (int, float)) and float(e["ts"]) > 0]
    created_ts = iso_to_ts(case_data.get("created_at"))
    started_ts = min(ts_list) if ts_list else created_ts

    finished_ts = 0.0
    for ev in reversed(events):
        ev_ts = ev.get("ts")
        if not isinstance(ev_ts, (int, float)):
            continue
        if ev.get("type") in ("done", "report", "verdicts", "error"):
            finished_ts = float(ev_ts)
            break
    if not finished_ts and ts_list:
        finished_ts = max(ts_list)
    if not finished_ts:
        finished_ts = created_ts

    status = str(case_data.get("status") or "")
    duration_sec = None
    if status == "done" and started_ts > 0 and finished_ts > started_ts:
        duration_sec = round(finished_ts - started_ts, 1)

    return {
        "started_ts": started_ts,
        "finished_ts": finished_ts,
        "duration_sec": duration_sec,
        "started_iso": ts_to_iso(started_ts) if started_ts else "",
        "finished_iso": ts_to_iso(finished_ts) if finished_ts else "",
    }


def _extract_case_error(case_data: Optional[Dict[str, Any]]) -> str:
    if not isinstance(case_data, dict):
        return ""
    for ev in reversed(case_data.get("events") or []):
        if isinstance(ev, dict) and ev.get("type") == "error" and ev.get("message"):
            return redact(str(ev["message"]))[:240]
    return "排查过程发生异常，未生成完整结论"


def _extract_stage_progress(case_data: Optional[Dict[str, Any]]) -> List[Dict[str, Any]]:
    if not isinstance(case_data, dict):
        return []
    stage_state: Dict[str, str] = {}
    stage_ts: Dict[str, float] = {}
    for ev in case_data.get("events") or []:
        if not isinstance(ev, dict):
            continue
        if ev.get("type") == "stage" and ev.get("stage"):
            st_key = str(ev["stage"])
            raw = str(ev.get("status") or "")
            if raw == "started":
                stage_state[st_key] = "running"
            elif raw == "done":
                stage_state[st_key] = "done"
            elif raw == "paused":
                stage_state[st_key] = "paused"
            if isinstance(ev.get("ts"), (int, float)):
                stage_ts[st_key] = float(ev["ts"])
        elif ev.get("type") == "error":
            # 把正在运行中的阶段标为 error
            for k, v in list(stage_state.items()):
                if v == "running":
                    stage_state[k] = "error"
    items = []
    for key, title in _STAGE_LABELS:
        st = stage_state.get(key, "pending")
        items.append(
            {
                "stage": key,
                "title": title,
                "status": st,
                "time": _format_hms(ts_to_iso(stage_ts[key])) if key in stage_ts else "",
            }
        )
    return items


def _summarize_case(
    incident: Dict[str, Any],
    sig_meta: Dict[str, Any],
    case_data: Optional[Dict[str, Any]],
) -> Dict[str, Any]:
    """统一解析告警对应的 AI 排查状态、复用标记、结论摘要、历史缺口与耗时。"""
    timing = _case_timing(case_data)
    missing_fields: List[str] = []
    repeat_count = int(incident.get("repeat_count") or 0)
    last_seen_ts = iso_to_ts(incident.get("last_seen"))

    if not isinstance(case_data, dict):
        if incident.get("ai_reason"):
            headline, summary = _split_conclusion(str(incident["ai_reason"]), incident["display_title"])
            return {
                "ai_stage": "triaged",
                "ai_status_label": "AI 初筛",
                "tag": "AI 初筛",
                "headline": headline,
                "summary": summary or ("；".join(str(r) for r in (incident.get("reasons") or [])[:2])),
                "one_line": "AI 初筛：%s" % (redact(str(incident["ai_reason"]))[:80]),
                "failure_reason": "",
                "questions": [],
                "duration_sec": None,
                "conclusion_generated_at": "",
                "conclusion_reused": False,
                "trigger_type": "triage",
                "stage_progress": [],
                "missing_fields": [],
                "timing": timing,
            }
        return {
            "ai_stage": "none",
            "ai_status_label": "未深度排查",
            "tag": "巡检告警",
            "headline": incident["display_title"],
            "summary": (
                "；".join(str(r) for r in (incident.get("reasons") or [])[:2])
                or "巡检已归并该告警签名，暂未触发深度 AI 排查，可点击「深度排查一次」获取完整根因与风险评估。"
            ),
            "one_line": "暂未深度排查（可点击详情页「深度排查一次」）",
            "failure_reason": "",
            "questions": [],
            "duration_sec": None,
            "conclusion_generated_at": "",
            "conclusion_reused": False,
            "trigger_type": "none",
            "stage_progress": [],
            "missing_fields": [],
            "timing": timing,
        }

    # 检查历史案卷可能缺失的字段
    if not case_data.get("source"):
        missing_fields.append("source（案卷来源缺失）")
    if not case_data.get("events"):
        missing_fields.append("events（执行时间流缺失）")
    if not case_data.get("risk_assessment"):
        missing_fields.append("risk_assessment（无结构化风险字段）")
    if not case_data.get("verdicts") and case_data.get("status") == "done":
        missing_fields.append("verdicts（无假设验证判定）")

    c_status = str(case_data.get("status") or "").strip().lower()
    raw_source = str(case_data.get("source") or "")
    trigger_type = str(case_data.get("trigger_type") or "")
    if not trigger_type:
        trigger_type = "manual_deep" if raw_source == "manual_deep" else ("auto" if raw_source == "patrol" else ("manual" if raw_source else "unknown"))

    verdicts = [v for v in (case_data.get("verdicts") or []) if isinstance(v, dict)]
    has_confirmed = any(str(v.get("verdict") or "").lower() == "confirmed" for v in verdicts)
    has_uncertain = any(str(v.get("verdict") or "").lower() == "uncertain" for v in verdicts)
    ev_facts_count = sum(
        len(eg.get("facts") or [])
        for eg in (case_data.get("evidence") or [])
        if isinstance(eg, dict)
    )
    conclusion_text = str(case_data.get("conclusion") or "").strip()
    if not conclusion_text and case_data.get("hypotheses"):
        first_h = case_data["hypotheses"][0]
        if isinstance(first_h, dict):
            conclusion_text = str(first_h.get("statement") or "").strip()

    stage_progress = _extract_stage_progress(case_data)
    questions = []
    if isinstance(case_data.get("plan"), dict):
        questions = [redact(str(q))[:200] for q in (case_data["plan"].get("questions") or []) if q]
    if not questions:
        for ev in reversed(case_data.get("events") or []):
            if isinstance(ev, dict) and ev.get("type") == "question":
                questions = [redact(str(q))[:200] for q in (ev.get("questions") or []) if q]
                break

    if c_status in ("running", "created"):
        queued = c_status == "created" and trigger_type == "auto"
        cur_stage = next((s["title"] for s in stage_progress if s["status"] == "running"), "取证分析")
        return {
            "ai_stage": "running",
            "ai_status_label": "排队中" if queued else "排查中",
            "tag": "等待排查" if queued else "AI 排查中",
            "headline": "已进入自动排查队列" if queued else "AI 正在执行「%s」" % cur_stage,
            "summary": "轮到此案卷后会自动开始取证。" if queued else "正在联合线上分支代码、生产只读库、线上日志与知识库自动取证，完成后将自动刷新结论与风险评估。",
            "one_line": "已排队，等待自动排查" if queued else "AI 正在执行 %s…" % cur_stage,
            "failure_reason": "",
            "questions": [],
            "duration_sec": None,
            "conclusion_generated_at": "",
            "conclusion_reused": False,
            "trigger_type": trigger_type,
            "stage_progress": stage_progress,
            "missing_fields": missing_fields,
            "timing": timing,
        }

    if c_status == "awaiting_user":
        first_q = questions[0] if questions else "需要补充上下文信息后继续排查"
        return {
            "ai_stage": "awaiting_user",
            "ai_status_label": "待补充信息",
            "tag": "等待人工补充",
            "headline": "AI 等待补充关键上下文",
            "summary": first_q,
            "one_line": "待人工补充：%s" % first_q[:70],
            "failure_reason": "",
            "questions": questions,
            "duration_sec": None,
            "conclusion_generated_at": "",
            "conclusion_reused": False,
            "trigger_type": trigger_type,
            "stage_progress": stage_progress,
            "missing_fields": missing_fields,
            "timing": timing,
        }

    if c_status == "error":
        fail_reason = _extract_case_error(case_data)
        headline, summary = _split_conclusion(conclusion_text, "自动排查执行失败，需人工介入")
        return {
            "ai_stage": "failed",
            "ai_status_label": "排查失败",
            "tag": "排查失败",
            "headline": headline if conclusion_text else "AI 排查中途异常失败",
            "summary": summary or fail_reason,
            "one_line": "排查失败：%s" % fail_reason[:72],
            "failure_reason": fail_reason,
            "questions": [],
            "duration_sec": None,
            "conclusion_generated_at": timing["finished_iso"] or str(case_data.get("created_at") or ""),
            "conclusion_reused": False,
            "trigger_type": trigger_type,
            "stage_progress": stage_progress,
            "missing_fields": missing_fields,
            "timing": timing,
        }

    # 已结束（done 或历史缺 status 兜底）
    is_insufficient = (
        (not has_confirmed and has_uncertain)
        or (not conclusion_text and ev_facts_count == 0)
        or any(k in conclusion_text for k in ("证据不足", "尚不能确认", "无法确认具体根因", "根因待定"))
    )
    finished_iso = timing["finished_iso"] or str(case_data.get("created_at") or "")
    finished_ts = timing["finished_ts"] or iso_to_ts(finished_iso)
    reused = bool(
        incident.get("conclusion_reused")
        or (repeat_count > 0 and finished_ts > 0 and last_seen_ts > finished_ts + 60)
        or (repeat_count > 0 and trigger_type == "auto")
    )
    headline, summary = _split_conclusion(conclusion_text, incident["display_title"])
    if not summary and verdicts:
        summary = redact(str(verdicts[0].get("note") or ""))[:220]

    if is_insufficient:
        return {
            "ai_stage": "insufficient",
            "ai_status_label": "复用结论·证据不足" if reused else "证据不足",
            "tag": "证据不足",
            "headline": headline or "现有证据不足以确认根因",
            "summary": summary or "部分取证缺失或关键假设仍为 uncertain，建议补充核对或点击「深度排查一次」。",
            "one_line": ("证据不足：" + (headline or conclusion_text))[:86],
            "failure_reason": "",
            "questions": [],
            "duration_sec": timing["duration_sec"],
            "conclusion_generated_at": finished_iso,
            "conclusion_reused": reused,
            "trigger_type": trigger_type,
            "stage_progress": stage_progress,
            "missing_fields": missing_fields,
            "timing": timing,
        }

    return {
        "ai_stage": "done",
        "ai_status_label": "复用历史结论" if reused else "已出结论",
        "tag": "已验证根因" if has_confirmed else "疑似根因",
        "headline": headline,
        "summary": summary,
        "one_line": (headline or conclusion_text or incident["display_title"])[:86],
        "failure_reason": "",
        "questions": [],
        "duration_sec": timing["duration_sec"],
        "conclusion_generated_at": finished_iso,
        "conclusion_reused": reused,
        "trigger_type": trigger_type,
        "stage_progress": stage_progress,
        "missing_fields": missing_fields,
        "timing": timing,
    }


def _derive_risk_assessment(
    incident: Dict[str, Any],
    case_data: Optional[Dict[str, Any]],
    case_summary: Dict[str, Any],
) -> Dict[str, Any]:
    """优先读案卷原生结构化 risk_assessment；缺失时基于已保存排查证据推导，不足则诚实标注待评估/证据不足。"""
    level_key_map = {
        "高风险": "high",
        "中风险": "medium",
        "低风险": "low",
        "证据不足": "insufficient",
        "待评估": "pending",
        "评估中": "running",
    }

    # 1. 原生结构化风险结果
    if isinstance(case_data, dict) and isinstance(case_data.get("risk_assessment"), dict):
        raw = case_data["risk_assessment"]
        r_level = str(raw.get("level") or "待评估")
        if r_level not in level_key_map:
            r_level = "待评估"
        return {
            "level": r_level,
            "level_key": level_key_map[r_level],
            "source_type": "structured",
            "source_label": "案卷结构化风险评估",
            "impact_scope": redact(str(raw.get("impact_scope") or "暂未说明具体影响范围"))[:300],
            "basis": [redact(str(x))[:220] for x in (raw.get("basis") or []) if x][:6],
            "pending_confirmations": [
                redact(str(x))[:220] for x in (raw.get("pending_confirmations") or []) if x
            ][:6],
        }

    ai_stage = case_summary.get("ai_stage")
    if ai_stage == "running":
        return {
            "level": "评估中",
            "level_key": "running",
            "source_type": "missing",
            "source_label": "AI 排查进行中",
            "impact_scope": "AI 正在取证并评估业务影响范围，请稍候。",
            "basis": [],
            "pending_confirmations": ["等待 AI 取证与验证阶段结束"],
        }

    # 2. 基于历史案卷已保存证据推导
    basis: List[str] = []
    pending: List[str] = []
    service = str(incident.get("service") or "unknown")
    count = int(incident.get("count") or 0)
    alert_rounds = int(incident.get("alert_rounds") or 1)
    title_text = "%s %s %s" % (service, incident.get("title") or "", incident.get("sample") or "")
    fund_hits = patrol_severity.fund_hits(title_text)

    if isinstance(case_data, dict):
        plan = case_data.get("plan") if isinstance(case_data.get("plan"), dict) else {}
        domain = str(plan.get("domain") or "").strip()
        verdicts = [v for v in (case_data.get("verdicts") or []) if isinstance(v, dict)]
        confirmed_v = [v for v in verdicts if str(v.get("verdict") or "").lower() == "confirmed"]
        uncertain_v = [v for v in verdicts if str(v.get("verdict") or "").lower() == "uncertain"]

        ev_facts: List[str] = []
        for eg in case_data.get("evidence") or []:
            if not isinstance(eg, dict):
                continue
            for fact in eg.get("facts") or []:
                if isinstance(fact, dict) and fact.get("title"):
                    ev_facts.append(redact(str(fact["title"]))[:120])
            for gap in eg.get("gaps") or []:
                if gap and len(pending) < 5:
                    g_text = redact(str(gap))[:180]
                    if g_text not in pending:
                        pending.append(g_text)
        for h in case_data.get("hypotheses") or []:
            if isinstance(h, dict):
                for gap in h.get("gaps") or []:
                    if gap and len(pending) < 5:
                        g_text = redact(str(gap))[:180]
                        if g_text not in pending:
                            pending.append(g_text)

        if domain and domain != "其他":
            basis.append("涉及业务域：%s（服务 %s）" % (domain, service))
        if fund_hits:
            basis.append("命中核心/资金链路关键词：%s" % "、".join(fund_hits[:4]))
        if incident.get("kind") == "rule":
            basis.append("对账规则直接命中 %d 条异常数据行" % count)
        elif count > 0:
            basis.append("本轮触发 %d 条，累计出现 %d 轮" % (count, alert_rounds))
        if incident.get("escalated") and incident.get("escalation_reason"):
            basis.append(str(incident["escalation_reason"]))
        if confirmed_v:
            basis.append("已验证假设：%s" % redact(str(confirmed_v[0].get("note") or ""))[:140])
        elif ev_facts:
            basis.append("已采集 %d 条取证事实（如：%s）" % (len(ev_facts), ev_facts[0][:60]))

        if ai_stage == "failed":
            fail_msg = case_summary.get("failure_reason") or "案卷执行异常"
            pending.insert(0, "自动排查失败：%s" % fail_msg[:140])
            return {
                "level": "待评估",
                "level_key": "pending",
                "source_type": "missing",
                "source_label": "排查失败·缺少完整风险依据",
                "impact_scope": "服务 %s（%s），自动排查中断，影响范围尚未核实。" % (service, domain or "未知业务域"),
                "basis": basis[:5],
                "pending_confirmations": pending[:5],
            }

        if ai_stage == "awaiting_user":
            for q in case_summary.get("questions") or []:
                if q not in pending:
                    pending.insert(0, q)
            return {
                "level": "待评估",
                "level_key": "pending",
                "source_type": "missing",
                "source_label": "等待人工补充上下文",
                "impact_scope": "服务 %s，缺少关键上下文信息，暂无法判定完整业务影响。" % service,
                "basis": basis[:5],
                "pending_confirmations": pending[:5],
            }

        # 历史案卷缺少 evidence 与 verdicts -> 待评估
        if not ev_facts and not verdicts:
            pending.append("历史案卷缺少取证事实与验证判定字段，无法自动推导业务风险。")
            return {
                "level": "待评估",
                "level_key": "pending",
                "source_type": "missing",
                "source_label": "历史案卷字段缺失",
                "impact_scope": "服务 %s（本轮 %d 条），历史案卷缺少结构化证据。" % (service, count),
                "basis": basis[:4],
                "pending_confirmations": pending[:5],
            }

        # 全部 uncertain / 证据不足
        if ai_stage == "insufficient" or (not confirmed_v and uncertain_v):
            scope = "服务 %s（%s），本轮 %d 条 / 累计 %d 轮；关键链路证据不完整，实际影响用户数与业务受损面待确认。" % (
                service,
                domain or "未明确业务域",
                count,
                alert_rounds,
            )
            if not pending:
                pending.append("根因假设均为 uncertain，需补充代码/数据复核后确认风险等级。")
            return {
                "level": "证据不足",
                "level_key": "insufficient",
                "source_type": "derived",
                "source_label": "基于已保存案卷证据推导（缺少结构化风险字段）",
                "impact_scope": scope,
                "basis": basis[:5],
                "pending_confirmations": pending[:5],
            }

        # 已确认根因：判断高 / 中 / 低风险
        conclusion_low = (str(case_data.get("conclusion") or "") + " " + str(confirmed_v[0].get("note") or "" if confirmed_v else "")).lower()
        is_false_positive = any(k in conclusion_low for k in ("规则误报", "重复售后单", "已由已完成", "客户端主动断开", "无需处理"))
        high_domain = domain in ("订单", "支付", "售后", "发票", "积分", "退款", "安全", "会员")
        if is_false_positive:
            r_level = "低风险"
            scope = "服务 %s（%s），已核实属规则误报或非核心受损场景，暂未发现直接业务资金损失。" % (service, domain or "业务校验")
        elif high_domain or fund_hits or incident.get("kind") == "rule" or incident.get("level") == "紧急":
            r_level = "高风险"
            scope = "服务 %s（%s），涉及核心/资金链路（本轮 %d 条 / 累计 %d 轮），根因已验证，需尽快确认业务影响并推进修复。" % (
                service,
                domain or "核心业务",
                count,
                alert_rounds,
            )
        else:
            r_level = "中风险"
            scope = "服务 %s（%s），已验证存在功能/接口异常（本轮 %d 条 / 累计 %d 轮），影响局部业务流程。" % (
                service,
                domain or "功能链路",
                count,
                alert_rounds,
            )
        return {
            "level": r_level,
            "level_key": level_key_map[r_level],
            "source_type": "derived",
            "source_label": "基于已保存案卷证据推导（无原生风险字段）",
            "impact_scope": scope,
            "basis": basis[:5],
            "pending_confirmations": pending[:5] if pending else ["核对线上受影响订单/用户的最终恢复状态"],
        }

    # 3. 无案卷：仅依据 AI 初筛或巡检定级
    ai_cat = str(incident.get("ai_category") or "")
    if incident.get("actionable") is False and ai_cat in ("业务提示", "参数或客户端异常", "攻击探测"):
        basis.append("AI 初筛分类为「%s」，判定无需研发处理" % ai_cat)
        if incident.get("ai_reason"):
            basis.append(str(incident["ai_reason"]))
        return {
            "level": "低风险",
            "level_key": "low",
            "source_type": "triage",
            "source_label": "基于 AI 初筛推导",
            "impact_scope": "服务 %s 属常规提示或外部噪声，预计无核心业务受损。" % service,
            "basis": basis[:4],
            "pending_confirmations": [],
        }

    if fund_hits:
        basis.append("命中资金/订单类关键词：%s" % "、".join(fund_hits[:4]))
    if incident.get("reasons"):
        basis.append(str(incident["reasons"][0])[:160])
    return {
        "level": "待评估",
        "level_key": "pending",
        "source_type": "missing",
        "source_label": "尚未完成深度排查",
        "impact_scope": "服务 %s（本轮 %d 条 / 累计 %d 轮），未生成深度排查案卷，业务影响范围待评估。" % (service, count, alert_rounds),
        "basis": basis[:4],
        "pending_confirmations": ["点击「深度排查一次」自动核查线上代码、数据库与日志以产出风险评估"],
    }


def _match_notifications_for_alert(
    incident: Dict[str, Any],
    all_ntfs: List[Dict[str, Any]],
) -> List[Dict[str, Any]]:
    sig = str(incident.get("signature") or "")
    svc = str(incident.get("service") or "")
    disp = str(incident.get("display_title") or "")
    raw_title = str(incident.get("title") or "")
    matched = []
    for n in all_ntfs:
        if not isinstance(n, dict):
            continue
        if sig and n.get("signature") == sig:
            matched.append(n)
            continue
        if n.get("signature"):
            continue
        # 兼容历史未记录 signature 的通知记录
        if n.get("service") == svc and (
            (disp and (n.get("alert_title") == disp or disp[:10] in (n.get("alert_title") or "")))
            or (raw_title and raw_title[:12] in (n.get("alert_title") or ""))
        ):
            matched.append(n)
    matched.sort(key=lambda x: iso_to_ts(x.get("sent_at")), reverse=True)
    return matched


def _summarize_alert_notification(
    incident: Dict[str, Any],
    sig_meta: Dict[str, Any],
    matched_ntfs: List[Dict[str, Any]],
) -> Dict[str, Any]:
    if matched_ntfs:
        latest = matched_ntfs[0]
        st = str(latest.get("status") or "已发送")
        key = "sent" if st == "已发送" else ("failed" if st == "发送失败" else "pending")
        return {
            "status": st,
            "status_key": key,
            "channel": str(latest.get("channel_type") or ""),
            "recipient": str(latest.get("recipient") or ""),
            "time": str(latest.get("time_hms") or _format_hms(latest.get("sent_at"))),
            "sent_at": str(latest.get("sent_at") or ""),
            "trigger_source": str(latest.get("trigger_source") or "自动巡检告警"),
            "error": str(latest.get("error") or ""),
            "record_id": str(latest.get("id") or ""),
            "count": len(matched_ntfs),
        }

    last_st = str(incident.get("last_notify_status") or sig_meta.get("last_notify_status") or "")
    if last_st == "发送失败":
        return {
            "status": "发送失败",
            "status_key": "failed",
            "channel": "",
            "recipient": "",
            "time": _format_hms(incident.get("last_notify_at") or sig_meta.get("last_notify_at") or ""),
            "sent_at": str(incident.get("last_notify_at") or sig_meta.get("last_notify_at") or ""),
            "trigger_source": "自动巡检告警",
            "error": str(incident.get("last_notify_error") or sig_meta.get("last_notify_error") or "推送失败"),
            "record_id": "",
            "count": 1,
        }

    if incident.get("notified") or sig_meta.get("notified_at"):
        sent_at = str(sig_meta.get("notified_at") or incident.get("last_seen") or "")
        return {
            "status": "已发送",
            "status_key": "sent",
            "channel": "钉钉/Webhook",
            "recipient": "值班告警群",
            "time": _format_hms(sent_at),
            "sent_at": sent_at,
            "trigger_source": "自动巡检告警",
            "error": "",
            "record_id": "",
            "count": 1,
        }

    should_notify = incident.get("level") in ("紧急", "严重") or (
        incident.get("kind") == "rule" and bool(getattr(settings, "notify_rule_hits", True))
    )
    if should_notify and not patrol_notify.configured():
        return {
            "status": "未配置渠道",
            "status_key": "unconfigured",
            "channel": "",
            "recipient": "",
            "time": "",
            "sent_at": "",
            "trigger_source": "",
            "error": "未配置有效的 Webhook / 钉钉通知渠道",
            "record_id": "",
            "count": 0,
        }
    return {
        "status": "未触发通知",
        "status_key": "not_triggered",
        "channel": "",
        "recipient": "",
        "time": "",
        "sent_at": "",
        "trigger_source": "",
        "error": "",
        "record_id": "",
        "count": 0,
    }


def _evaluate_human_intervention(
    item: Dict[str, Any],
    case_summary: Dict[str, Any],
    risk: Dict[str, Any],
    ntf_summary: Dict[str, Any],
) -> Dict[str, Any]:
    """统一判定是否需要人工介入、首要原因与推荐可执行动作。"""
    if item.get("status") == "已恢复" or item.get("muted"):
        return {"needed": False, "reason": "", "actions": ["deep_investigate", "view_logs"]}

    ai_stage = case_summary.get("ai_stage")
    actions: List[str] = []
    reason = ""

    if ai_stage == "failed":
        reason = "AI 排查失败（%s），需人工接手或重新深度排查" % (case_summary.get("failure_reason") or "执行异常")[:60]
        actions = ["deep_investigate", "claim", "view_logs", "resolve"]
    elif ai_stage == "awaiting_user":
        q0 = (case_summary.get("questions") or ["缺少关键上下文"])[0]
        reason = "AI 等待人工补充信息：%s" % q0[:60]
        actions = ["reply_case", "claim", "view_logs"]
    elif ntf_summary.get("status_key") == "failed":
        reason = "通知发送失败（%s），需确认渠道与告警触达" % (ntf_summary.get("error") or "请求失败")[:50]
        actions = ["retry_notify", "claim", "deep_investigate", "view_logs"]
    elif ai_stage == "insufficient":
        reason = "AI 排查证据不足，根因尚未确认，需人工核对缺口或深度重查"
        actions = ["deep_investigate", "view_logs", "claim", "resolve"]
    elif item.get("level") == "紧急":
        reason = "相同告警高频触发已升级为「紧急」，需优先人工确认与处置"
        actions = ["claim", "resolve", "deep_investigate", "view_logs"]
    elif risk.get("level") == "高风险":
        reason = "AI 评估为高风险，需人工确认业务影响并执行修复"
        actions = ["claim", "resolve", "view_logs", "deep_investigate"]
    elif item.get("level") == "严重":
        reason = "严重告警处于待处理状态，待人工确认结论并处置"
        actions = ["claim", "resolve", "deep_investigate", "view_logs"]
    else:
        return {"needed": False, "reason": "", "actions": ["deep_investigate", "view_logs", "claim"]}

    return {"needed": True, "reason": reason, "actions": actions}


def _build_duty_status(state: PatrolState, all_items: List[Dict[str, Any]]) -> Dict[str, Any]:
    """根据运行端真实状态输出：值守中 / 暂停 / 巡检异常 / 状态未知，以及监控覆盖范围。"""
    last = state.last_run()
    last_at = last.get("t") if isinstance(last, dict) else None
    last_err = patrol_engine.last_error() or (str(last.get("error") or "") if isinstance(last, dict) else "")
    scheduler_active = patrol_scheduler.is_scheduler_active()
    running_now = patrol_engine.is_running()

    if settings.demo_mode:
        demo_st = read_json(settings.demo_dir / "status.json", {})
        last_at = (demo_st.get("last_run_at") if isinstance(demo_st, dict) else None) or last_at
        state_label = "暂停"
        state_key = "paused"
        reason = "演示回放模式，实盘巡检已暂停"
    elif not settings.patrol_enabled:
        state_label = "暂停"
        state_key = "paused"
        reason = "值守开关已关闭，可在系统设置中重新开启"
    elif last_err or (isinstance(last, dict) and last.get("complete") is False):
        state_label = "巡检异常"
        state_key = "error"
        reason = redact(last_err) if last_err else "最近一轮巡检存在服务查询不完整或失败，请检查数据源连通性"
    elif not scheduler_active and not running_now:
        if last_at:
            state_label = "巡检异常"
            state_key = "error"
            reason = "值守开关已开启，但后台定时调度器未运行"
        else:
            state_label = "状态未知"
            state_key = "unknown"
            reason = "后台调度器状态未就绪且尚无巡检记录"
    elif not last_at and not running_now:
        state_label = "状态未知"
        state_key = "unknown"
        reason = "值守已启动，暂未产出首轮巡检记录"
    else:
        state_label = "值守中"
        state_key = "active"
        reason = (
            "正在执行本轮巡检…"
            if running_now
            else "自动值守运行中 · 每 %d 分钟日志巡检 / 每 %d 分钟对账核查"
            % (settings.patrol_interval_min, settings.patrol_rule_interval_min)
        )

    eff_services = log_patrol.effective_services()
    sql_rules = rule_patrol.load_rules()
    overrides = _load_rule_overrides()
    sql_enabled = 0
    for raw in sql_rules:
        rid = str(raw.get("id") or "")
        ov = overrides.get(rid) or {}
        en = ov.get("enabled") if "enabled" in ov else (not state.is_muted("rule:%s" % rid))
        if en:
            sql_enabled += 1
    custom_rules = _load_custom_rules()
    log_enabled = len([r for r in custom_rules if r.get("enabled")])
    channels = load_channels()
    webhook_ready_cnt = len(enabled_webhook_channels()) + (1 if settings.dingtalk_webhook else 0)
    next_at = patrol_scheduler.compute_next_run_iso()

    return {
        "state": state_label,
        "state_key": state_key,
        "reason": reason,
        "running": running_now,
        "scheduler_active": scheduler_active,
        "patrol_enabled": bool(settings.patrol_enabled),
        "last_run_at": last_at or "",
        "last_run_display": _format_md_hms(last_at) if last_at else "暂无巡检记录",
        "last_run_relative": _relative_time(last_at) if last_at else "未执行",
        "last_run_kinds": str(last.get("kinds") or "") if isinstance(last, dict) else "",
        "next_run_at": next_at,
        "last_error": redact(last_err)[:240] if last_err else "",
        "coverage": {
            "services": eff_services,
            "service_count": len(eff_services),
            "sql_rules_enabled": sql_enabled,
            "sql_rules_total": len(sql_rules),
            "log_rules_enabled": log_enabled,
            "log_rules_total": len(custom_rules),
            "channels_total": len(channels),
            "channels_ready": webhook_ready_cnt,
            "notify_configured": bool(patrol_notify.configured()),
            "llm_ready": bool(settings.deepseek_api_key and patrol_runtime.orchestrator is not None),
            "patrol_interval_min": int(settings.patrol_interval_min),
            "patrol_rule_interval_min": int(settings.patrol_rule_interval_min),
            "patrol_log_window": str(settings.patrol_log_window),
        },
    }


# ---------- 告警总览核心聚合 ----------


def _classify_incidents(
    state: PatrolState,
    hours: int = 24,
    notifications: Optional[List[Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """把 PatrolState 事件映射为 AI 值守处置队列模型（含排查进度、风险、通知与待人工介入判定）。"""
    all_ntfs = notifications if notifications is not None else load_notifications()
    if settings.demo_mode:
        demo_inc = read_json(settings.demo_dir / "incidents.json", {"items": []})
        raw_items = demo_inc.get("items") if isinstance(demo_inc, dict) else []
        raw_items = [x for x in (raw_items or []) if isinstance(x, dict)]
        log_runs = []
        last_log_run_ts = max((iso_to_ts(x.get("last_seen")) for x in raw_items), default=0.0)
    else:
        log_runs = [
            r
            for r in state.runs
            if isinstance(r, dict)
            and r.get("kinds") in ("logs", "all", "manual")
            and (
                r.get("complete") is not False
                or int(r.get("signatures") or 0) > 0
                or int(r.get("errors") or 0) > 0
            )
        ]
        last_log_run_ts = iso_to_ts(log_runs[-1].get("t")) if log_runs else 0.0
        raw_items = state.incident_payload(hours)

    user_states = _load_alert_states()
    items = []
    case_cache: Dict[str, Optional[Dict[str, Any]]] = {}

    for inc in raw_items:
        sig = str(inc.get("signature") or "")
        sig_meta = state.get_signature(sig) or {}
        last_seen_ts = iso_to_ts(inc.get("last_seen"))
        override = user_states.get(sig) or {}

        if inc.get("status") == "已静默":
            status = "已恢复"
            raw_status = "已静默"
        elif override.get("status") in ("待处理", "已恢复"):
            status = override["status"]
            raw_status = inc.get("status") or status
        else:
            is_active = bool(last_log_run_ts and last_seen_ts >= last_log_run_ts - 35 * 60)
            if not last_log_run_ts:
                is_active = True
            status = "待处理" if is_active else "已恢复"
            raw_status = inc.get("status") or ""

        # 重复告警统计与高频触发等级提升
        freq = state.frequency_stats(sig, window_min=patrol_severity.HIGH_FREQ_WINDOW_MIN)
        alert_rounds = max(1, int(inc.get("alert_rounds") or 0), int(freq["total_rounds"] or 0))
        repeat_count = max(0, int(inc.get("repeat_count") or 0), alert_rounds - 1)

        base_level = str(inc.get("base_level") or _map_level(inc))
        if inc.get("escalated"):
            level = _map_level(inc)
            escalated = True
            escalation_reason = str(inc.get("escalation_reason") or "")
        else:
            text_for_noise = "%s %s %s" % (
                inc.get("service") or "",
                inc.get("title") or "",
                inc.get("sample") or "",
            )
            is_noise = bool(patrol_severity.known_noise(text_for_noise))
            baseline_counts = state.previous_counts(sig, patrol_severity.BASELINE_ROUNDS)
            spike = patrol_severity.is_spike(inc.get("count"), baseline_counts)
            is_baseline_steady = bool(
                sig_meta.get("baseline")
                and not spike
                and str(inc.get("severity") or "") == "一般"
                and not (inc.get("case_id") or sig_meta.get("case_id"))
                and inc.get("actionable") is not True
            )
            esc = patrol_severity.evaluate_frequency_escalation(
                base_level=base_level,
                recent_1h_rounds=freq["recent_1h_rounds"],
                recent_1h_hits=freq["recent_1h_hits"],
                total_hit_rounds=alert_rounds,
                muted=(inc.get("status") == "已静默"),
                is_noise=is_noise,
                actionable=inc.get("actionable"),
                ai_category=inc.get("ai_category"),
                is_baseline_steady=is_baseline_steady,
            )
            level = esc["level"]
            base_level = esc["base_level"]
            escalated = esc["escalated"]
            escalation_reason = esc["reason"]

        case_id = inc.get("case_id") or sig_meta.get("case_id")
        if case_id:
            if case_id not in case_cache:
                case_cache[case_id] = _load_case_file(case_id)
            case_data = case_cache[case_id]
        else:
            case_data = None

        base_item = {
            "id": inc.get("id") or sig,
            "signature": sig,
            "kind": inc.get("kind") or "log",
            "title": redact(inc.get("title") or sig),
            "display_title": redact(_display_title(inc)),
            "service": inc.get("service") or "unknown",
            "level": level,
            "base_level": base_level,
            "escalated": escalated,
            "escalation_reason": redact(escalation_reason),
            "raw_severity": inc.get("severity") or "一般",
            "status": status,
            "raw_status": raw_status,
            "muted": inc.get("status") == "已静默",
            "count": int(inc.get("count") or 0),
            "baseline": int(inc.get("baseline") or 0),
            "alert_rounds": alert_rounds,
            "repeat_count": repeat_count,
            "recent_1h_rounds": freq["recent_1h_rounds"],
            "recent_1h_hits": freq["recent_1h_hits"],
            "first_seen": inc.get("first_seen") or sig_meta.get("first_seen") or "",
            "last_seen": inc.get("last_seen") or "",
            "time_hms": _format_hms(inc.get("last_seen")),
            "last_seen_display": _format_md_hms(inc.get("last_seen")),
            "relative_time": _relative_time(inc.get("last_seen")),
            "sample": redact(inc.get("sample") or ""),
            "rows": redact_obj(inc.get("rows") or []),
            "reasons": redact_obj(inc.get("reasons") or []),
            "ai_category": inc.get("ai_category"),
            "ai_reason": redact(inc.get("ai_reason") or "") if inc.get("ai_reason") else None,
            "actionable": inc.get("actionable"),
            "case_id": case_id,
            "matched_record": inc.get("matched_record"),
            "action": redact(inc.get("action") or "") if inc.get("action") else None,
            "notified": bool(inc.get("notified")),
            "last_notify_status": inc.get("last_notify_status") or "",
            "last_notify_error": redact(str(inc.get("last_notify_error") or "")),
            "last_notify_at": inc.get("last_notify_at"),
            "conclusion_reused": bool(inc.get("conclusion_reused")),
            "assignee": str(override.get("assignee") or "").strip(),
        }

        case_summary = _summarize_case(base_item, sig_meta, case_data)
        risk = _derive_risk_assessment(base_item, case_data, case_summary)
        matched_ntfs = _match_notifications_for_alert(base_item, all_ntfs)
        ntf_summary = _summarize_alert_notification(base_item, sig_meta, matched_ntfs)
        human = _evaluate_human_intervention(base_item, case_summary, risk, ntf_summary)

        base_item.update(
            {
                "ai_stage": case_summary["ai_stage"],
                "ai_status_label": case_summary["ai_status_label"],
                "one_line_conclusion": case_summary["one_line"],
                "conclusion_generated_at": case_summary["conclusion_generated_at"],
                "conclusion_generated_display": _format_md_hms(case_summary["conclusion_generated_at"])
                if case_summary["conclusion_generated_at"]
                else "",
                "conclusion_reused": case_summary["conclusion_reused"],
                "case_duration_sec": case_summary["duration_sec"],
                "case_trigger_type": case_summary["trigger_type"],
                "risk_level": risk["level"],
                "risk_level_key": risk["level_key"],
                "risk_source_type": risk["source_type"],
                "risk_impact_scope": risk["impact_scope"],
                "notify_status": ntf_summary["status"],
                "notify_status_key": ntf_summary["status_key"],
                "notify_channel": ntf_summary["channel"],
                "notify_recipient": ntf_summary["recipient"],
                "notify_time": ntf_summary["time"],
                "notify_error": ntf_summary["error"],
                "notify_record_id": ntf_summary["record_id"],
                "needs_human": human["needed"],
                "human_reason": human["reason"],
            }
        )
        items.append(base_item)

    # 默认优先展示需要人工介入的事件 -> 排查中 -> 其他待处理 -> 已恢复
    items.sort(
        key=lambda x: (
            0
            if x["needs_human"]
            else (1 if x["ai_stage"] == "running" else (2 if x["status"] == "待处理" else 3)),
            0
            if x["ai_stage"] in ("failed", "awaiting_user")
            else (1 if x["notify_status_key"] == "failed" else (2 if x["ai_stage"] == "insufficient" else 3)),
            LEVEL_RANK.get(x["level"], 9),
            RISK_RANK.get(x["risk_level"], 9),
            -iso_to_ts(x.get("last_seen")),
        )
    )
    return {
        "items": items,
        "last_log_run_ts": last_log_run_ts,
        "log_runs": log_runs,
        "case_cache": case_cache,
    }


def _build_trend(state: PatrolState, hours: int, classified_items: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    if settings.demo_mode:
        demo_trend = read_json(settings.demo_dir / "trend.json", {"buckets": []})
        raw_b = demo_trend.get("buckets") if isinstance(demo_trend, dict) else []
        return [
            {
                "t": str(b.get("t") or ""),
                "label": _format_hm(b.get("t")),
                "triggers": int(b.get("signatures") or 0),
                "severe": int(b.get("severe") or 0),
                "errors": int(b.get("errors") or 0),
                "top_alert": classified_items[0]["display_title"] if classified_items else "演示巡检",
                "top_service": classified_items[0]["service"] if classified_items else "",
            }
            for b in (raw_b or [])
            if isinstance(b, dict)
        ]

    cutoff = time.time() - max(1, hours) * 3600
    log_runs = [
        r
        for r in state.runs
        if isinstance(r, dict)
        and r.get("kinds") in ("logs", "all", "manual")
        and (
            r.get("complete") is not False
            or int(r.get("signatures") or 0) > 0
            or int(r.get("errors") or 0) > 0
        )
        and iso_to_ts(r.get("t")) >= cutoff
    ]
    if not log_runs:
        return []

    if len(log_runs) > 28:
        step = max(1, len(log_runs) // 28)
        sampled = log_runs[::step]
        if sampled[-1] is not log_runs[-1]:
            sampled.append(log_runs[-1])
        log_runs = sampled

    buckets = []
    for run in log_runs:
        t_iso = str(run.get("t") or "")
        t_ts = iso_to_ts(t_iso)
        nearby = [
            item
            for item in classified_items
            if abs(iso_to_ts(item.get("last_seen")) - t_ts) <= 1200
        ]
        nearby.sort(key=lambda x: (LEVEL_RANK.get(x["level"], 9), -int(x.get("count") or 0)))
        top = nearby[0] if nearby else (classified_items[0] if classified_items else None)
        buckets.append(
            {
                "t": t_iso,
                "label": _format_hm(t_iso),
                "triggers": int(run.get("signatures") or run.get("incidents") or 0),
                "severe": int(run.get("severe") or 0),
                "errors": int(run.get("errors") or 0),
                "top_alert": top["display_title"] if top else "日志巡检告警",
                "top_service": top["service"] if top else "",
            }
        )
    return buckets


def _collect_window_case_stats(
    all_items: List[Dict[str, Any]],
    case_cache: Dict[str, Optional[Dict[str, Any]]],
    hours: int,
) -> Dict[str, Any]:
    """按案卷去重统计窗口内自动排查次数与真实出结论中位用时。"""
    cutoff = time.time() - max(1, hours) * 3600
    seen_cases: Dict[str, Dict[str, Any]] = {}

    # 1. 从当前窗口告警关联的案卷采集（按 case_id 去重）
    for item in all_items:
        cid = item.get("case_id")
        if not cid or cid in seen_cases:
            continue
        cdata = case_cache.get(cid)
        if isinstance(cdata, dict):
            seen_cases[cid] = cdata

    # 2. 补充时间窗内已创建/完成的 patrol 案卷（避免告警被静默或归档后遗漏去重统计）
    if patrol_runtime.store is not None and not settings.demo_mode:
        for cid, c_obj in list(patrol_runtime.store.cases.items()):
            if cid in seen_cases:
                continue
            if getattr(c_obj, "source", "") not in ("patrol", "manual_deep"):
                continue
            cdata = c_obj.to_dict()
            t_info = _case_timing(cdata)
            ref_ts = t_info["finished_ts"] or t_info["started_ts"]
            if ref_ts >= cutoff:
                seen_cases[cid] = cdata

    auto_case_ids = set()
    auto_done_ids = set()
    concluded_ids = set()
    durations: List[float] = []

    for cid, cdata in seen_cases.items():
        src = str(cdata.get("source") or "")
        st = str(cdata.get("status") or "").lower()
        t_info = _case_timing(cdata)
        ref_ts = t_info["finished_ts"] or t_info["started_ts"]
        in_window = (ref_ts >= cutoff) if ref_ts > 0 else True
        if src == "patrol" and in_window:
            auto_case_ids.add(cid)
            if st == "done":
                auto_done_ids.add(cid)
        if st == "done":
            concluded_ids.add(cid)
            if t_info["duration_sec"] is not None and in_window:
                durations.append(float(t_info["duration_sec"]))

    # 若当前短窗口内没有新完成案卷，检查关联案卷本身的真实耗时并明确标注口径
    median_sec = round(float(statistics.median(durations)), 1) if durations else None
    return {
        "auto_cases_deduped": len(auto_case_ids),
        "auto_cases_done_deduped": len(auto_done_ids),
        "concluded_cases_deduped": len(concluded_ids),
        "durations_count": len(durations),
        "median_conclusion_sec": median_sec,
        "median_conclusion_label": _format_duration_zh(median_sec),
    }


def _compute_auto_notify_stats(notifications: List[Dict[str, Any]], hours: int) -> Dict[str, Any]:
    """自动通知成功率 = 成功发送次数 / 实际发送尝试次数（不含渠道连通性测试与待发送）。"""
    cutoff = time.time() - max(1, hours) * 3600 if hours > 0 else 0.0
    attempts = 0
    sent = 0
    failed = 0
    for n in notifications:
        if not isinstance(n, dict):
            continue
        if cutoff > 0 and iso_to_ts(n.get("sent_at")) < cutoff:
            continue
        src = str(n.get("trigger_source") or "")
        if n.get("service") == "alert-platform" or src == "渠道测试":
            continue
        st = str(n.get("status") or "")
        if st == "已发送":
            attempts += 1
            sent += 1
        elif st == "发送失败":
            attempts += 1
            failed += 1
    rate = round((float(sent) / float(attempts)) * 100.0, 1) if attempts > 0 else None
    return {
        "attempts": attempts,
        "sent": sent,
        "failed": failed,
        "success_rate": rate,
        "success_rate_label": ("%.1f%%" % rate) if rate is not None else "暂无发送尝试",
    }


@router.get("/overview")
async def platform_overview(
    hours: int = Query(24, ge=1, le=168),
    service: Optional[str] = None,
):
    state = PatrolState()
    all_ntfs = load_notifications()
    classified = _classify_incidents(state, hours=hours, notifications=all_ntfs)
    all_items = classified["items"]
    case_cache = classified["case_cache"]

    scope_label = "近 7 天" if hours == 168 else ("近 %d 小时" % hours)

    # 队列筛选统计（按窗口内全部事件）
    needs_human_items = [x for x in all_items if x["needs_human"]]
    running_items = [x for x in all_items if x["ai_stage"] == "running"]
    concluded_items = [x for x in all_items if x["ai_stage"] in ("done", "insufficient")]
    pending_all = [x for x in all_items if x["status"] == "待处理"]
    recovered_all = [x for x in all_items if x["status"] == "已恢复"]
    escalated_items = [x for x in all_items if x.get("escalated")]

    case_stats = _collect_window_case_stats(all_items, case_cache, hours)
    notify_stats = _compute_auto_notify_stats(all_ntfs, hours)
    duty = _build_duty_status(state, all_items)

    # 按告警级别统计（含高频升级产生的「紧急」）
    level_counts = {
        "critical": len([x for x in all_items if x["level"] == "紧急"]),
        "severe": len([x for x in all_items if x["level"] == "严重"]),
        "warning": len([x for x in all_items if x["level"] == "警告"]),
        "info": len([x for x in all_items if x["level"] == "提示"]),
        "total": len(all_items),
    }

    risk_counts = {
        "high": len([x for x in all_items if x["risk_level"] == "高风险"]),
        "medium": len([x for x in all_items if x["risk_level"] == "中风险"]),
        "low": len([x for x in all_items if x["risk_level"] == "低风险"]),
        "insufficient": len([x for x in all_items if x["risk_level"] == "证据不足"]),
        "pending": len([x for x in all_items if x["risk_level"] in ("待评估", "评估中")]),
    }

    filtered_events = all_items
    if service and service != "全部服务":
        filtered_events = [x for x in all_items if x.get("service") == service]

    services = sorted(
        {item.get("service") for item in all_items if item.get("service")} | set(KNOWN_SERVICES)
    )

    workbench_kpis = {
        "ai_investigating": {
            "value": len(running_items),
            "scope": "%s · 当前运行中告警" % scope_label,
        },
        "ai_concluded": {
            "value": len(concluded_items),
            "deduped_cases": case_stats["concluded_cases_deduped"],
            "auto_cases_deduped": case_stats["auto_cases_deduped"],
            "scope": "%s · 按案卷去重 %d 份（自动排查 %d 份）"
            % (scope_label, case_stats["concluded_cases_deduped"], case_stats["auto_cases_deduped"]),
        },
        "needs_human": {
            "value": len(needs_human_items),
            "scope": "%s · 未恢复且需人工介入" % scope_label,
        },
        "median_conclusion": {
            "seconds": case_stats["median_conclusion_sec"],
            "label": case_stats["median_conclusion_label"],
            "sample_size": case_stats["durations_count"],
            "scope": (
                "%s · %d 份已出结论案卷实测起止耗时" % (scope_label, case_stats["durations_count"])
                if case_stats["durations_count"] > 0
                else "%s · 窗口内暂无已出结论案卷" % scope_label
            ),
        },
    }

    return {
        "duty": duty,
        "workbench_kpis": workbench_kpis,
        "summary_metrics": {
            "scope_label": scope_label,
            "auto_cases_deduped": case_stats["auto_cases_deduped"],
            "auto_cases_done_deduped": case_stats["auto_cases_done_deduped"],
            "notify_attempts": notify_stats["attempts"],
            "notify_sent": notify_stats["sent"],
            "notify_failed": notify_stats["failed"],
            "notify_success_rate": notify_stats["success_rate"],
            "notify_success_rate_label": notify_stats["success_rate_label"],
            "escalated_count": len(escalated_items),
        },
        "queue_counts": {
            "needs_human": len([x for x in filtered_events if x["needs_human"]]),
            "running": len([x for x in filtered_events if x["ai_stage"] == "running"]),
            "concluded": len([x for x in filtered_events if x["ai_stage"] in ("done", "insufficient")]),
            "all": len(filtered_events),
        },
        # 保留旧 kpis 字段兼容调用方
        "kpis": {
            "pending": len(pending_all),
            "severe": level_counts["critical"] + level_counts["severe"],
            "severe_total": level_counts["critical"] + level_counts["severe"],
            "today_triggered": len(all_items),
            "today_recovered": len(recovered_all),
        },
        "trend": _build_trend(state, hours, all_items),
        "pending_alerts": needs_human_items[:20],
        "events": filtered_events,
        "level_counts": level_counts,
        "risk_counts": risk_counts,
        "services": services,
        "meta": {
            "env": settings.log_env,
            "env_label": _env_label(settings.log_env),
            "patrol_enabled": bool(settings.patrol_enabled),
            "patrol_running": patrol_engine.is_running(),
            "last_run_at": duty["last_run_at"],
            "next_run_at": duty["next_run_at"],
            "demo_mode": bool(settings.demo_mode),
            "duty_state": duty["state"],
            "duty_state_key": duty["state_key"],
        },
    }


def _format_window_zh(window_str: str) -> str:
    text = (window_str or "30m").strip().lower()
    m = re.fullmatch(r"(\d+)\s*([a-z]*)", text)
    if not m:
        return text or "30 分钟"
    num = m.group(1)
    unit = m.group(2)
    if unit in ("h", "hr", "hour", "hours"):
        return "%s 小时" % num
    if unit in ("d", "day", "days"):
        return "%s 天" % num
    return "%s 分钟" % num


def _split_conclusion(text: str, fallback_title: str) -> Tuple[str, str]:
    clean = re.sub(
        r"^\s*(?:【(?:根因判断|根因分析|根因|排查结论|最终判断|最终结论|结论)】\s*[:：]?|(?:告警根因为|根因为|根因判断|根因分析|排查结论|结论)\s*[:：]?)\s*",
        "",
        (text or "").strip(),
    )
    if not clean:
        return fallback_title, ""
    sentences = [s.strip() for s in re.split(r"[。\n]+", clean) if s.strip()]
    first = sentences[0]
    rest = "。".join(sentences[1:]).strip()
    if len(first) > 42 and "，" in first:
        clauses = [c.strip() for c in first.split("，") if c.strip()]
        head = clauses[0]
        if len(head) < 14 and len(clauses) > 1:
            head = head + "，" + clauses[1]
            tail_clauses = clauses[2:]
        else:
            tail_clauses = clauses[1:]
        tail = "，".join(tail_clauses)
        if tail:
            rest = (tail + "。" + (" " + rest if rest else "")).strip()
        first = head
    if rest and not rest.endswith(("。", "！", "!", ".", "）")):
        rest += "。"
    return first[:64], rest[:280]


def _extract_recommendations(case_data: Optional[Dict[str, Any]], incident: Dict[str, Any]) -> List[str]:
    recs: List[str] = []
    if incident.get("action"):
        for part in re.split(r"(?:\n|(?=\d+\.\s))", str(incident["action"])):
            cleaned = re.sub(r"^\d+[.、]\s*", "", part.strip()).strip()
            if cleaned and cleaned not in recs:
                recs.append(redact(cleaned)[:220])
    report = str((case_data or {}).get("report") or "")
    if report:
        in_section = False
        for line in report.splitlines():
            s = line.strip()
            if s.startswith("## "):
                if in_section:
                    break
                if any(k in s for k in ("处置", "建议", "修复", "处理")):
                    in_section = True
                continue
            if in_section and s.startswith(("-", "*", "1.", "2.", "3.", "4.", "1、", "2、", "3、")):
                cleaned = re.sub(r"^[-*\d.、\s]+", "", s)
                cleaned = re.sub(r"（(?:建议|实测|约束|未知)）([。.]?)$", r"\1", cleaned).strip()
                if cleaned and "AI 不写生产库" not in cleaned and cleaned not in recs:
                    recs.append(redact(cleaned)[:220])
                    if len(recs) >= 4:
                        break
    if not recs:
        if incident.get("ai_reason"):
            recs.append("核查 %s 服务相关链路日志与上下游响应状态。" % (incident.get("service") or "对应"))
        else:
            recs.append("查看该服务同期 ERROR 日志与调用链上下文，必要时点击「深度排查一次」获取完整代码与数据定位。")
    return recs[:4]


def _extract_time_hint(text: str, fallback: str) -> str:
    m = re.search(r"(\d{2}:\d{2}:\d{2}(?:\.\d{1,3})?)", text or "")
    if m:
        val = m.group(1)
        if "." in val:
            head, ms = val.split(".", 1)
            return "%s.%s" % (head, ms.ljust(3, "0")[:3])
        return "%s.000" % val
    return fallback


def _load_signature_samples(signature: str, limit: int = 8) -> List[Dict[str, Any]]:
    conn = archive_db.read_conn()
    if conn is None:
        return []
    try:
        rows = conn.execute(
            "SELECT id, kind, content, log_time, trace_id, thread, logger, stack, first_seen, last_seen "
            "FROM samples WHERE signature = ? "
            "ORDER BY CASE WHEN kind = 'raw' THEN 0 ELSE 1 END, COALESCE(log_time, last_seen, first_seen) DESC LIMIT ?",
            (signature, limit),
        ).fetchall()
        return [dict(r) for r in rows]
    except Exception:  # noqa: BLE001
        return []
    finally:
        conn.close()


def _extract_keyword_hint(incident: Dict[str, Any]) -> str:
    title = str(incident.get("title") or "")
    svc = str(incident.get("service") or "").lower()
    for token in re.findall(r"[A-Za-z][A-Za-z0-9_]{4,}", title):
        low = token.lower()
        if low not in ("system", "error", "servlet", "exception", "service", "alarm", "alarmlogger", svc):
            return token[:40]
    return ""


def _alert_log_window(item: Dict[str, Any], samples: List[Dict[str, Any]]) -> Tuple[str, str]:
    """为事件构造精准的日志回查时间窗口（ISO）。"""
    last_ts = iso_to_ts(item.get("last_seen"))
    first_ts = iso_to_ts(item.get("first_seen"))
    if samples:
        s_ts = iso_to_ts(samples[0].get("log_time") or samples[0].get("last_seen"))
        if s_ts > 0:
            last_ts = max(last_ts, s_ts)
    if last_ts <= 0:
        return "", ""
    # 默认回查最近出现前后窗口（最多跨 2 小时，避免拉取过多无关历史）
    if first_ts > 0 and 0 <= last_ts - first_ts <= 7200:
        from_ts = first_ts - 300
    else:
        from_ts = last_ts - 1800
    to_ts = last_ts + 300
    return ts_to_iso(from_ts), ts_to_iso(to_ts)


def _parse_log_evidence_jump(
    source_text: str,
    detail_text: str,
    incident: Dict[str, Any],
    samples: List[Dict[str, Any]],
) -> Dict[str, Any]:
    """从日志证据来源/正文提取可回查的服务、时间窗口、关键词与定位线索。"""
    combined = (source_text or "") + " " + (detail_text or "")
    svc_match = re.search(r"service\s*=\s*([a-zA-Z0-9_\-]+)", combined)
    service = svc_match.group(1) if svc_match else str(incident.get("service") or "")
    if service == "roki_aio_goods":
        service = "goods"

    kw_match = re.search(r"keyword\s*=\s*([^\s，,;；]+)", source_text or "")
    keyword = kw_match.group(1).strip("'\"") if kw_match else ""
    if not keyword:
        trace_m = re.search(r"traceId\s*[=:]\s*([A-Za-z0-9_\-]{6,})", combined, re.IGNORECASE)
        if trace_m:
            keyword = trace_m.group(1)
    if not keyword:
        keyword = _extract_keyword_hint(incident)

    from_iso = ""
    to_iso = ""
    highlight_time = ""

    rng = _DATE_RANGE_RE.search(combined)
    if rng:
        d1, t1, d2, t2 = rng.group(1), rng.group(2), rng.group(3) or rng.group(1), rng.group(4)
        s1 = "%s %s" % (d1, t1 if len(t1) == 8 else t1 + ":00")
        s2 = "%s %s" % (d2, t2 if len(t2) == 8 else t2 + ":59")
        ts1, ts2 = iso_to_ts(s1), iso_to_ts(s2)
        if ts1 > 0 and ts2 >= ts1:
            from_iso = ts_to_iso(ts1 - 120)
            to_iso = ts_to_iso(ts2 + 120)
            highlight_time = s1
    else:
        dt_m = _FULL_DT_RE.search(combined)
        if dt_m:
            dt_str = dt_m.group(1).replace("T", " ")
            ts = iso_to_ts(dt_str)
            if ts > 0:
                from_iso = ts_to_iso(ts - 600)
                to_iso = ts_to_iso(ts + 600)
                highlight_time = dt_str

    if not from_iso or not to_iso:
        from_iso, to_iso = _alert_log_window(incident, samples)

    return {
        "service": service,
        "from_time": from_iso,
        "to_time": to_iso,
        "keyword": keyword[:60],
        "signature": str(incident.get("signature") or ""),
        "highlight_time": highlight_time,
        "highlight_text": (keyword or str(incident.get("display_title") or ""))[:60],
    }


def _parse_code_evidence_ref(source_text: str, detail_text: str) -> Optional[Dict[str, Any]]:
    """从代码证据来源提取仓库、文件、行号与可读性（基于线上分支只读镜像）。"""
    for text in (source_text or "", detail_text or ""):
        m = _CODE_PATH_RE.search(text)
        if not m:
            continue
        raw_path = m.group(1).strip().rstrip(".,;:")
        lines = (m.group(2) or "").strip()
        rel = code_tool.normalize_code_path(raw_path)
        repo = code_tool.infer_repo_from_path(rel) or ""
        readable = code_tool.is_readable_code_path(rel)
        return {
            "repo": repo or "未记录仓库",
            "file": Path(rel).name,
            "path": rel,
            "lines": lines,
            "readable": readable,
        }
    return None


def _parse_evidence_item(
    agent: str,
    fact: Dict[str, Any],
    incident: Dict[str, Any],
    samples: List[Dict[str, Any]],
    fallback_time: str,
) -> Dict[str, Any]:
    kind, kind_label = _AGENT_KIND_MAP.get(agent, ("other", "取证"))
    f_title = redact(str(fact.get("title") or "")).strip()
    f_detail = redact(str(fact.get("detail") or "")).strip()
    f_source = redact(str(fact.get("source") or "")).strip()
    ev_time = _extract_time_hint(f_detail + " " + f_source, fallback_time)

    log_jump = None
    code_ref = None
    locatable = False

    if kind == "log":
        log_jump = _parse_log_evidence_jump(f_source, f_detail, incident, samples)
        locatable = bool(log_jump.get("service") and log_jump.get("from_time"))
    elif kind == "code":
        code_ref = _parse_code_evidence_ref(f_source, f_detail)
        locatable = bool(code_ref)
    elif kind in ("db", "knowledge"):
        locatable = bool(f_source)

    return {
        "kind": kind,
        "kind_label": kind_label,
        "agent": agent,
        "time": ev_time,
        "title": f_title,
        "detail": f_detail,
        "source": f_source or ("Agent: " + agent),
        "locatable": locatable,
        "log_jump": log_jump,
        "code_ref": code_ref,
    }


@router.get("/alerts/{signature}/lifecycle")
async def get_alert_lifecycle(signature: str, limit: int = Query(100, ge=1, le=500)):
    """返回同一告警签名的发生记录、连续案卷和恢复状态。"""
    record = alert_lifecycle.series_record(signature, limit)
    if not record:
        raise HTTPException(status_code=404, detail="告警生命周期记录不存在")
    return record


@router.get("/alerts/{signature}")
async def get_alert_detail(signature: str, case_id: Optional[str] = None):
    state = PatrolState()
    all_ntfs = load_notifications()
    classified = _classify_incidents(state, hours=168, notifications=all_ntfs)
    item = next((x for x in classified["items"] if x["signature"] == signature), None)

    if item is None:
        arc = archive_query.get_alert(signature)
        if not arc or not arc.get("alert"):
            raise HTTPException(status_code=404, detail="告警事件不存在")
        a = arc["alert"]
        raw_inc = {
            "id": a.get("latest_incident_id") or signature,
            "signature": signature,
            "kind": a.get("kind") or "log",
            "title": a.get("title") or signature,
            "service": a.get("service") or "unknown",
            "severity": a.get("severity") or "一般",
            "status": a.get("status") or "新问题",
            "count": int(a.get("total_count_est") or 1),
            "baseline": 0,
            "first_seen": a.get("first_seen") or "",
            "last_seen": a.get("last_seen") or "",
            "sample": "",
            "reasons": [],
            "ai_category": a.get("ai_category"),
            "ai_reason": a.get("ai_reason"),
            "actionable": a.get("actionable"),
            "case_id": (a.get("case_ids") or [None])[-1],
        }
        sig_meta_fb = state.get_signature(signature) or {}
        item = {
            "id": raw_inc["id"],
            "signature": signature,
            "kind": raw_inc["kind"],
            "title": redact(raw_inc["title"]),
            "display_title": redact(_display_title(raw_inc)),
            "service": raw_inc["service"],
            "level": _map_level(raw_inc),
            "base_level": _map_level(raw_inc),
            "escalated": False,
            "escalation_reason": "",
            "raw_severity": raw_inc["severity"],
            "status": "已恢复",
            "raw_status": raw_inc["status"],
            "muted": raw_inc["status"] == "已静默",
            "count": raw_inc["count"],
            "baseline": 0,
            "alert_rounds": max(1, int(a.get("days_seen") or 1)),
            "repeat_count": max(0, int(a.get("days_seen") or 1) - 1),
            "first_seen": raw_inc["first_seen"],
            "last_seen": raw_inc["last_seen"],
            "time_hms": _format_hms(raw_inc["last_seen"]),
            "last_seen_display": _format_md_hms(raw_inc["last_seen"]),
            "relative_time": _relative_time(raw_inc["last_seen"]),
            "sample": "",
            "rows": [],
            "reasons": [],
            "ai_category": raw_inc["ai_category"],
            "ai_reason": raw_inc["ai_reason"],
            "actionable": raw_inc["actionable"],
            "case_id": raw_inc["case_id"] or sig_meta_fb.get("case_id"),
            "action": None,
            "notified": False,
            "conclusion_reused": False,
        }

    sig_meta = state.get_signature(signature) or {}
    active_case_id = case_id or item.get("case_id") or sig_meta.get("case_id")
    case_data = _load_case_file(active_case_id)
    samples = _load_signature_samples(signature, limit=8)
    alert_states = _load_alert_states()
    st_override = alert_states.get(signature) or {}
    assignee = str(st_override.get("assignee") or "").strip()

    # 案卷历史（含首次自动排查与手动深度排查）
    raw_history = list(sig_meta.get("case_history") or [])
    inc_obj = state.incident_by_signature(signature)
    if isinstance(inc_obj, dict):
        for h in inc_obj.get("case_history") or []:
            if isinstance(h, dict) and h.get("case_id") and not any(x.get("case_id") == h["case_id"] for x in raw_history):
                raw_history.append(h)
    if active_case_id and not any(isinstance(h, dict) and h.get("case_id") == active_case_id for h in raw_history):
        raw_history.append(
            {
                "case_id": active_case_id,
                "trigger_type": (case_data or {}).get("trigger_type") or ("auto" if (case_data or {}).get("source") == "patrol" else "manual"),
                "created_at": (case_data or {}).get("created_at") or "",
            }
        )
    case_history = []
    for h in raw_history:
        if not isinstance(h, dict) or not h.get("case_id"):
            continue
        hc = case_data if h["case_id"] == active_case_id else _load_case_file(h["case_id"])
        t_type = h.get("trigger_type") or ((hc or {}).get("trigger_type") or ("auto" if (hc or {}).get("source") == "patrol" else "manual"))
        case_history.append(
            {
                "case_id": h["case_id"],
                "trigger_type": t_type,
                "trigger_label": "深度排查（人工）" if t_type == "manual_deep" else ("自动排查" if t_type == "auto" else "排查案卷"),
                "status": (hc or {}).get("status") or "unknown",
                "created_at": h.get("created_at") or (hc or {}).get("created_at") or "",
                "active": h["case_id"] == active_case_id,
            }
        )
    case_history.reverse()

    case_summary = _summarize_case(item, sig_meta, case_data)
    risk = _derive_risk_assessment(item, case_data, case_summary)
    matched_ntfs = _match_notifications_for_alert(item, all_ntfs)
    ntf_summary = _summarize_alert_notification(item, sig_meta, matched_ntfs)
    human = _evaluate_human_intervention(item, case_summary, risk, ntf_summary)

    # 1. 提炼排查证据（按 logs / code / db / knowledge 均衡抽取，每路最多 3 条，总计最多 10 条）
    evidences: List[Dict[str, Any]] = []
    default_ev_time = _format_hms_ms(
        (samples[0].get("log_time") or samples[0].get("last_seen")) if samples else item.get("last_seen")
    )
    if isinstance(case_data, dict):
        sample_idx = 0
        for ev_group in case_data.get("evidence") or []:
            if not isinstance(ev_group, dict):
                continue
            agent = str(ev_group.get("agent") or "logs")
            per_agent = 0
            for fact in ev_group.get("facts") or []:
                if not isinstance(fact, dict) or not str(fact.get("title") or "").strip():
                    continue
                fallback_t = default_ev_time
                if agent == "logs" and sample_idx < len(samples):
                    fallback_t = _format_hms_ms(
                        samples[sample_idx].get("log_time") or samples[sample_idx].get("last_seen")
                    )
                    sample_idx += 1
                evidences.append(_parse_evidence_item(agent, fact, item, samples, fallback_t))
                per_agent += 1
                if per_agent >= 3 or len(evidences) >= 10:
                    break
            if len(evidences) >= 10:
                break

    # 若证据少于 3 条，补充真实归档日志样本（支持回查高亮）
    win_from, win_to = _alert_log_window(item, samples)
    for s in samples:
        if len(evidences) >= 4:
            break
        content = redact(str(s.get("content") or "").strip())
        if not content:
            continue
        first_line = content.splitlines()[0][:72]
        if any(e["title"] == first_line for e in evidences):
            continue
        raw_t = str(s.get("log_time") or s.get("last_seen") or s.get("first_seen") or "")
        s_ts = iso_to_ts(raw_t)
        s_from = ts_to_iso(s_ts - 300) if s_ts > 0 else win_from
        s_to = ts_to_iso(s_ts + 300) if s_ts > 0 else win_to
        stack = redact(str(s.get("stack") or "").strip())
        trace_id = redact(str(s.get("trace_id") or "").strip())
        evidences.append(
            {
                "kind": "sample",
                "kind_label": "日志样本",
                "agent": "logs",
                "time": _format_hms_ms(raw_t),
                "title": first_line,
                "detail": content + ("\n" + stack[:1000] if stack else ""),
                "source": str(s.get("logger") or item.get("service") or "归档日志样本"),
                "locatable": True,
                "log_jump": {
                    "service": "goods" if item.get("service") == "roki_aio_goods" else item.get("service"),
                    "from_time": s_from,
                    "to_time": s_to,
                    "keyword": trace_id or _extract_keyword_hint(item),
                    "signature": signature,
                    "highlight_id": "arc-%s" % s["id"],
                    "highlight_time": raw_t,
                    "highlight_text": first_line[:50],
                },
                "code_ref": None,
            }
        )

    if not evidences and item.get("sample"):
        evidences.append(
            {
                "kind": "sample",
                "kind_label": "巡检样本",
                "agent": "logs",
                "time": _format_hms_ms(item.get("last_seen") or ""),
                "title": item["sample"].splitlines()[0][:72],
                "detail": item["sample"],
                "source": item.get("service") or "巡检样本",
                "locatable": bool(item.get("service") and win_from),
                "log_jump": {
                    "service": "goods" if item.get("service") == "roki_aio_goods" else item.get("service"),
                    "from_time": win_from,
                    "to_time": win_to,
                    "keyword": _extract_keyword_hint(item),
                    "signature": signature,
                    "highlight_time": item.get("last_seen") or "",
                    "highlight_text": item["sample"].splitlines()[0][:50],
                },
                "code_ref": None,
            }
        )

    # 假设与验证明细
    hypo_map = {}
    for h in (case_data or {}).get("hypotheses") or []:
        if isinstance(h, dict) and h.get("id") is not None:
            hypo_map[h["id"]] = h
    verdict_items = []
    for v in (case_data or {}).get("verdicts") or []:
        if not isinstance(v, dict):
            continue
        hid = v.get("hypothesis_id")
        h = hypo_map.get(hid) or {}
        v_code = str(v.get("verdict") or "uncertain").lower()
        v_label = {"confirmed": "已验证", "rejected": "已排除", "uncertain": "证据不足"}.get(v_code, "待确认")
        verdict_items.append(
            {
                "hypothesis_id": hid,
                "statement": redact(str(h.get("statement") or ("假设 %s" % hid))),
                "confidence": h.get("confidence"),
                "verdict": v_code,
                "verdict_label": v_label,
                "note": redact(str(v.get("note") or ""))[:320],
            }
        )

    recommendations = _extract_recommendations(case_data, item)

    # 2. 匹配关联规则
    rules = _collect_all_rules(state)
    matched_rule = None
    if signature.startswith("rule:"):
        rid = signature[5:]
        matched_rule = next((r for r in rules if r["id"] == rid), None)
    if matched_rule is None:
        matched_rule = next((r for r in rules if r.get("service") == item.get("service")), None)

    # 3. 真实时间线（标明执行者与结果，区分 AI 研判、系统自动发送、人工操作）
    timeline_entries: List[Dict[str, Any]] = []

    first_iso = item.get("first_seen") or item.get("last_seen") or ""
    first_ts = iso_to_ts(first_iso)
    if first_ts > 0:
        timeline_entries.append(
            {
                "ts": first_ts,
                "time": _format_md_hms(first_iso),
                "actor": "系统巡检",
                "actor_type": "system",
                "label": "告警首次触发",
                "result": "服务 %s · 级别 %s" % (item.get("service"), item.get("base_level") or item.get("level")),
                "tone": "dark",
            }
        )

    last_iso = item.get("last_seen") or ""
    last_ts = iso_to_ts(last_iso)
    if item.get("repeat_count", 0) > 0 and last_ts > first_ts + 5:
        timeline_entries.append(
            {
                "ts": last_ts,
                "time": _format_md_hms(last_iso),
                "actor": "系统巡检",
                "actor_type": "system",
                "label": "重复告警累计（第 %d 轮）" % item.get("alert_rounds", 1),
                "result": "本轮 %d 条 · 累计重复 %d 次%s"
                % (
                    int(item.get("count") or 0),
                    int(item.get("repeat_count") or 0),
                    " · 沿用原案卷结论" if case_summary["conclusion_reused"] else "",
                ),
                "tone": "amber" if item.get("escalated") else "dark",
            }
        )

    if item.get("escalated") and item.get("escalation_reason"):
        esc_iso = (inc_obj or {}).get("escalated_at") or last_iso or first_iso
        esc_ts = iso_to_ts(esc_iso) or last_ts
        timeline_entries.append(
            {
                "ts": esc_ts + 0.1,
                "time": _format_md_hms(esc_iso),
                "actor": "系统巡检",
                "actor_type": "system",
                "label": "高频触发等级提升",
                "result": item["escalation_reason"],
                "tone": "red",
            }
        )

    if item.get("ai_reason"):
        triage_iso = str(sig_meta.get("ai_triaged_at") or first_iso or last_iso)
        triage_ts = iso_to_ts(triage_iso)
        timeline_entries.append(
            {
                "ts": triage_ts + 0.2 if triage_ts else 0.0,
                "time": _format_md_hms(triage_iso) if triage_ts else "—",
                "actor": "AI 研判",
                "actor_type": "ai",
                "label": "AI 初筛研判",
                "result": "%s · %s" % (item.get("ai_category") or "初筛", item["ai_reason"][:100]),
                "tone": "blue",
            }
        )

    # 案卷真实事件里程碑
    if isinstance(case_data, dict):
        timing = case_summary["timing"]
        is_deep_manual = case_summary["trigger_type"] == "manual_deep"
        start_actor = "人工触发 · AI 深度排查" if is_deep_manual else "AI 排查"
        start_ts = timing["started_ts"]
        if start_ts > 0:
            timeline_entries.append(
                {
                    "ts": start_ts,
                    "time": _format_md_hms(timing["started_iso"]),
                    "actor": start_actor,
                    "actor_type": "human" if is_deep_manual else "ai",
                    "label": "启动深度排查（案卷 %s）" % active_case_id
                    if is_deep_manual
                    else "启动自动排查（案卷 %s）" % active_case_id,
                    "result": "覆盖线上代码、生产库、日志与知识库" if is_deep_manual else "严重告警首次自动立案",
                    "tone": "blue",
                }
            )

        # 检查是否产生风险评估事件或 verdicts 事件
        risk_ts = 0.0
        for ev in case_data.get("events") or []:
            if not isinstance(ev, dict) or not isinstance(ev.get("ts"), (int, float)):
                continue
            ev_type = ev.get("type")
            if ev_type == "risk_assessment":
                risk_ts = float(ev["ts"])
            elif ev_type == "verdicts" and not risk_ts:
                risk_ts = float(ev["ts"])
            elif ev_type == "question":
                timeline_entries.append(
                    {
                        "ts": float(ev["ts"]),
                        "time": _format_md_hms(ts_to_iso(ev["ts"])),
                        "actor": "AI 排查",
                        "actor_type": "ai",
                        "label": "等待人工补充信息",
                        "result": "；".join(str(q) for q in (ev.get("questions") or [])[:2])[:140],
                        "tone": "amber",
                    }
                )
            elif ev_type == "resume":
                timeline_entries.append(
                    {
                        "ts": float(ev["ts"]),
                        "time": _format_md_hms(ts_to_iso(ev["ts"])),
                        "actor": "人工操作",
                        "actor_type": "human",
                        "label": "补充信息并恢复排查",
                        "result": redact(str(ev.get("message") or "已提交补充信息"))[:120],
                        "tone": "green",
                    }
                )

        fin_ts = timing["finished_ts"]
        if case_summary["ai_stage"] == "failed":
            timeline_entries.append(
                {
                    "ts": fin_ts or start_ts,
                    "time": _format_md_hms(ts_to_iso(fin_ts)) if fin_ts else "—",
                    "actor": "AI 排查",
                    "actor_type": "ai",
                    "label": "AI 排查失败",
                    "result": case_summary["failure_reason"][:140],
                    "tone": "red",
                }
            )
        elif case_summary["ai_stage"] in ("done", "insufficient"):
            dur_str = ("耗时 %s · " % _format_duration_zh(timing["duration_sec"])) if timing["duration_sec"] else ""
            timeline_entries.append(
                {
                    "ts": fin_ts or start_ts,
                    "time": _format_md_hms(ts_to_iso(fin_ts)) if fin_ts else "—",
                    "actor": "AI 排查",
                    "actor_type": "ai",
                    "label": "AI 完成排查（证据不足）" if case_summary["ai_stage"] == "insufficient" else "AI 完成排查",
                    "result": dur_str + case_summary["headline"][:90],
                    "tone": "amber" if case_summary["ai_stage"] == "insufficient" else "blue",
                }
            )
            if risk_ts or fin_ts:
                r_ts = risk_ts or (fin_ts + 0.1)
                timeline_entries.append(
                    {
                        "ts": r_ts,
                        "time": _format_md_hms(ts_to_iso(r_ts)),
                        "actor": "AI 研判",
                        "actor_type": "ai",
                        "label": "业务风险评估",
                        "result": "%s · %s" % (risk["level"], risk["source_label"]),
                        "tone": "red" if risk["level"] == "高风险" else ("amber" if risk["level"] in ("中风险", "证据不足") else "green"),
                    }
                )

    # 真实通知流水
    for n in matched_ntfs[:5]:
        n_ts = iso_to_ts(n.get("sent_at"))
        src = str(n.get("trigger_source") or "自动巡检告警")
        is_manual_ntf = src in ("人工手动推送", "失败重试")
        ok = n.get("status") == "已发送"
        timeline_entries.append(
            {
                "ts": n_ts,
                "time": _format_md_hms(n.get("sent_at")) if n_ts else (n.get("time_hms") or "—"),
                "actor": "人工操作" if is_manual_ntf else "系统自动发送",
                "actor_type": "human" if is_manual_ntf else "auto_notify",
                "label": "%s · %s（%s）" % (src, n.get("channel_type") or "通知", n.get("recipient") or ""),
                "result": (
                    "发送成功（%s ms）" % n.get("latency_ms", 0)
                    if ok
                    else "发送失败：%s" % (n.get("error") or "请求异常")[:120]
                ),
                "tone": "green" if ok else "red",
            }
        )
    if not matched_ntfs and ntf_summary["status_key"] == "failed":
        n_ts = iso_to_ts(ntf_summary["sent_at"])
        timeline_entries.append(
            {
                "ts": n_ts,
                "time": _format_md_hms(ntf_summary["sent_at"]) if n_ts else "—",
                "actor": "系统自动发送",
                "actor_type": "auto_notify",
                "label": "自动告警通知发送失败",
                "result": ntf_summary["error"] or "推送失败",
                "tone": "red",
            }
        )
    elif not matched_ntfs and item.get("notified"):
        n_ts = iso_to_ts(sig_meta.get("notified_at") or item.get("last_seen"))
        timeline_entries.append(
            {
                "ts": n_ts,
                "time": _format_md_hms(sig_meta.get("notified_at") or item.get("last_seen")) if n_ts else "—",
                "actor": "系统自动发送",
                "actor_type": "auto_notify",
                "label": "自动告警通知已发送",
                "result": "已推送至已配置告警通道",
                "tone": "green",
            }
        )

    # 人工操作记录（优先读结构化 actions，兼容旧 claimed_at / updated_at）
    recorded_actions = st_override.get("actions") or []
    if recorded_actions:
        for act in recorded_actions[-10:]:
            if not isinstance(act, dict):
                continue
            a_ts = iso_to_ts(act.get("at"))
            timeline_entries.append(
                {
                    "ts": a_ts,
                    "time": _format_md_hms(act.get("at")) if a_ts else "—",
                    "actor": "人工操作 · %s" % (act.get("actor") or "值班运维"),
                    "actor_type": "human",
                    "label": str(act.get("label") or "人工操作"),
                    "result": str(act.get("result") or ""),
                    "tone": str(act.get("tone") or "green"),
                }
            )
    else:
        if st_override.get("claimed_at") and assignee:
            c_ts = iso_to_ts(st_override["claimed_at"])
            timeline_entries.append(
                {
                    "ts": c_ts,
                    "time": _format_md_hms(st_override["claimed_at"]) if c_ts else "—",
                    "actor": "人工操作 · %s" % assignee,
                    "actor_type": "human",
                    "label": "认领告警",
                    "result": "已指派给 %s 跟进处置" % assignee,
                    "tone": "green",
                }
            )
        if st_override.get("updated_at") and st_override.get("status"):
            u_ts = iso_to_ts(st_override["updated_at"])
            timeline_entries.append(
                {
                    "ts": u_ts,
                    "time": _format_md_hms(st_override["updated_at"]) if u_ts else "—",
                    "actor": "人工操作",
                    "actor_type": "human",
                    "label": "更新告警状态为「%s」" % st_override["status"],
                    "result": "人工静默" if st_override.get("muted") else "人工处置更新",
                    "tone": "green",
                }
            )

    timeline_entries.sort(key=lambda x: x["ts"], reverse=True)
    timeline = [
        {
            "time": x["time"],
            "actor": x["actor"],
            "actor_type": x["actor_type"],
            "label": x["label"],
            "result": x["result"],
            "tone": x["tone"],
        }
        for x in timeline_entries
    ]

    matched_logs_text = (
        "%s 条 / SQL 对账" % item["count"]
        if item.get("kind") == "rule"
        else "%s 条 / %s" % (item["count"], _format_window_zh(settings.patrol_log_window))
    )

    return {
        "event": item,
        "ai": {
            "status": case_summary["ai_status_label"],
            "status_key": case_summary["ai_stage"],
            "completed_time": _format_md_hms(case_summary["conclusion_generated_at"])
            if case_summary["conclusion_generated_at"]
            else (item.get("time_hms") or "—"),
            "conclusion_generated_at": case_summary["conclusion_generated_at"],
            "conclusion_reused": case_summary["conclusion_reused"],
            "duration_sec": case_summary["duration_sec"],
            "duration_label": _format_duration_zh(case_summary["duration_sec"]),
            "trigger_type": case_summary["trigger_type"],
            "tag": case_summary["tag"],
            "headline": case_summary["headline"],
            "summary": case_summary["summary"],
            "failure_reason": case_summary["failure_reason"],
            "questions": case_summary["questions"],
            "stage_progress": case_summary["stage_progress"],
            "verdicts": verdict_items,
            "evidences": evidences,
            "recommendations": recommendations,
            "recommendation": recommendations[0] if recommendations else "",
            "report_markdown": redact(str((case_data or {}).get("report") or ""))[:12000],
            "case_id": active_case_id,
            "case_history": case_history,
            "legacy_missing_fields": case_summary["missing_fields"],
        },
        "risk": risk,
        "human_intervention": human,
        "notification": ntf_summary,
        "notifications": matched_ntfs[:10],
        "info": {
            "service": item["service"],
            "first_seen": _format_md_hms(item.get("first_seen")),
            "last_seen": _format_md_hms(item.get("last_seen")),
            "trigger_time": item["time_hms"],
            "matched_logs": matched_logs_text,
            "alert_rounds": item.get("alert_rounds", 1),
            "repeat_count": item.get("repeat_count", 0),
            "assignee": assignee or "未认领",
            "claimed": bool(assignee),
            "rule_id": matched_rule["id"] if matched_rule else "",
            "rule_name": matched_rule["name"] if matched_rule else "",
            "log_keyword": _extract_keyword_hint(item),
            "log_window_from": win_from,
            "log_window_to": win_to,
        },
        "timeline": timeline,
    }


@router.post("/alerts/{signature}/deep-investigate")
async def deep_investigate_alert(signature: str):
    """对指定告警强制执行一次深度排查（覆盖线上分支代码、生产只读库、日志与知识库，无视之前是否排查过）。"""
    state = PatrolState()
    inc = state.incident_by_signature(signature)
    fallback_snapshot = None
    if inc is None:
        arc = archive_query.get_alert(signature)
        if arc and arc.get("alert"):
            a = arc["alert"]
            fallback_snapshot = {
                "id": a.get("latest_incident_id") or signature,
                "signature": signature,
                "kind": a.get("kind") or "log",
                "title": a.get("title") or signature,
                "service": a.get("service") or "unknown",
                "severity": a.get("severity") or "严重",
                "status": a.get("status") or "新问题",
                "count": int(a.get("total_count_est") or 1),
                "baseline": 0,
                "first_seen": a.get("first_seen") or now_iso(),
                "last_seen": a.get("last_seen") or now_iso(),
                "sample": "",
                "reasons": [],
                "case_id": (a.get("case_ids") or [None])[-1],
            }
    prev_cid = (inc or fallback_snapshot or {}).get("case_id") or (state.get_signature(signature) or {}).get("case_id")
    prev_case = _load_case_file(prev_cid)
    samples = _load_signature_samples(signature, limit=5)

    res = await patrol_engine.trigger_deep_investigation(
        signature,
        incident_snapshot=fallback_snapshot,
        samples=samples,
        previous_case=prev_case,
    )
    if not res.get("ok"):
        raise HTTPException(status_code=int(res.get("code") or 400), detail=res.get("error") or "深度排查启动失败")

    _append_human_action(
        signature,
        "值班运维",
        "手动发起深度排查一次",
        "已创建案卷 %s（读取线上分支代码、生产只读库与日志）" % res.get("case_id"),
        tone="blue",
    )
    return res


@router.post("/alerts/{signature}/reply")
async def reply_alert_case(signature: str, req: AlertReplyReq):
    """告警处于「等待人工补充」状态时，直接提交补充信息继续排查。"""
    if settings.demo_mode:
        raise HTTPException(status_code=503, detail="演示模式只读，不继续排查")
    text = (req.text or "").strip()
    if not text:
        raise HTTPException(status_code=400, detail="补充信息不能为空")
    state = PatrolState()
    inc = state.incident_by_signature(signature)
    sig_meta = state.get_signature(signature) or {}
    cid = (inc or {}).get("case_id") or sig_meta.get("case_id")
    if not cid or patrol_runtime.store is None or patrol_runtime.orchestrator is None:
        raise HTTPException(status_code=404, detail="未找到可继续的排查案卷或大模型未就绪")
    case = patrol_runtime.store.get(cid)
    if case is None:
        raise HTTPException(status_code=404, detail="案卷不存在")
    if case.status in ("running", "created"):
        raise HTTPException(status_code=409, detail="排查正在进行中")
    case.history.append({"role": "user", "content": text})
    case.status = "running"
    case.emit("resume", {"message": redact(text)[:160]})
    patrol_runtime.store.save(case)
    _append_human_action(signature, "值班运维", "补充排查上下文", redact(text)[:140], tone="green")
    asyncio.create_task(
        patrol_engine._finish_case(case, dict(inc or {"signature": signature, "title": signature}), trigger_source="AI 排查结论")
    )
    return {"ok": True, "case_id": cid}


@router.get("/code-snippet")
async def get_code_snippet(
    path: str = Query(..., min_length=1),
    lines: str = "",
    context: int = Query(6, ge=0, le=30),
):
    """安全只读读取代码证据对应的线上分支镜像源码片段，严格限制在镜像目录内。"""
    start_line = 1
    max_lines = 40
    if lines:
        nums = [int(n) for n in re.findall(r"\d+", lines)]
        if nums:
            lo = min(nums)
            hi = max(nums)
            start_line = max(1, lo - context)
            max_lines = min(120, max(20, (hi - lo) + context * 2 + 1))
    result = await asyncio.to_thread(code_tool.read_file, path, max_lines, start_line)
    if not result.get("ok"):
        raise HTTPException(status_code=404, detail=result.get("error") or "无法读取代码片段")
    return {
        "ok": True,
        "path": path,
        "start_line": result.get("start_line", start_line),
        "end_line": result.get("end_line", start_line),
        "total_lines": result.get("total_lines", 0),
        "content": redact(str(result.get("content") or "")),
    }


@router.post("/alerts/{signature}/claim")
async def claim_alert(signature: str, req: Optional[AlertClaimReq] = None):
    assignee = ((req.assignee if req else "") or "值班运维").strip()[:40]
    alert_states = _load_alert_states()
    current = dict(alert_states.get(signature) or {})
    now_str = now_iso()
    current["assignee"] = assignee
    current["claimed_at"] = now_str
    alert_states[signature] = current
    _save_alert_states(alert_states)
    _append_human_action(signature, assignee, "认领告警", "已由 %s 接手处理" % assignee, tone="green")
    return {"ok": True, "signature": signature, "assignee": assignee, "claimed_at": now_str}


@router.post("/alerts/{signature}/status")
async def update_alert_status(signature: str, req: AlertStatusReq):
    status = (req.status or "").strip()
    if status not in ("待处理", "已恢复", "已静默"):
        raise HTTPException(status_code=400, detail="状态只支持 待处理 / 已恢复 / 已静默")
    state = PatrolState()
    alert_states = _load_alert_states()
    current = dict(alert_states.get(signature) or {})
    if status == "已静默":
        state.mute(signature, req.reason or "人工静默")
        state.save()
        current.update({"status": "已恢复", "muted": True, "updated_at": now_iso()})
        action_label = "静默告警签名"
        action_res = req.reason or "后续巡检将静默该签名"
    else:
        if state.is_muted(signature):
            state.unmute(signature)
            state.save()
        current.update({"status": status, "muted": False, "updated_at": now_iso()})
        action_label = "标记告警已恢复" if status == "已恢复" else "重新打开告警"
        action_res = req.reason or ("状态已更新为「%s」" % status)
    if status in ("已恢复", "已静默"):
        try:
            alert_lifecycle.resolve_series(
                signature,
                "manual_muted" if status == "已静默" else "manual_recovered",
            )
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(status_code=500, detail="告警生命周期更新失败：%s" % exc) from exc
    alert_states[signature] = current
    _save_alert_states(alert_states)
    _append_human_action(signature, "值班运维", action_label, action_res, tone="green")
    return {"ok": True, "signature": signature, "status": status}


@router.post("/alerts/{signature}/notify")
async def notify_alert_manually(signature: str, req: Optional[AlertNotifyReq] = None):
    state = PatrolState()
    inc = state.incident_by_signature(signature)
    if not inc:
        raise HTTPException(status_code=404, detail="告警不存在")
    channels = load_channels()
    channel = None
    if req and req.channel_id:
        channel = next((c for c in channels if c.get("id") == req.channel_id), None)
    if channel is None:
        enabled = enabled_webhook_channels()
        channel = enabled[0] if enabled else (channels[0] if channels else None)
    if channel is None:
        raise HTTPException(status_code=400, detail="请先在系统设置中配置通知渠道")

    result = await asyncio.to_thread(
        send_via_channel,
        channel,
        _display_title(inc),
        inc.get("service") or "unknown",
        _map_level(inc),
        _format_hms(inc.get("last_seen")),
        inc.get("sample") or "",
        signature=signature,
        case_id=str(inc.get("case_id") or ""),
        trigger_source="人工手动推送",
    )
    if not result.get("developing"):
        _append_human_action(
            signature,
            "值班运维",
            "手动推送告警通知",
            result.get("message") or ("发送成功" if result.get("ok") else "发送失败"),
            tone="green" if result.get("ok") else "red",
        )
    return result


# ---------- 日志检索接口 ----------


_RANGE_SECONDS = {
    "15m": 15 * 60,
    "30m": 30 * 60,
    "1h": 3600,
    "6h": 6 * 3600,
    "24h": 24 * 3600,
    "7d": 7 * 86400,
    "all": 0,
}


def _infer_log_level(text: str, default: str = "ERROR") -> str:
    match = _LOG_LEVEL_RE.search(text or "")
    if not match:
        return default
    val = match.group(1).upper()
    return "WARN" if val == "WARNING" else val


def _format_raw_log(
    full_time: str,
    level: str,
    service: str,
    trace_id: str,
    thread: str,
    logger_name: str,
    content: str,
    stack: str,
) -> str:
    time_part = str(full_time or "").replace("T", " ").split("+")[0]
    header_parts = [time_part or "—", level or "ERROR"]
    meta_parts = ["[%s]" % (service or "unknown")]
    if trace_id:
        meta_parts.append("[traceId=%s]" % trace_id)
    if thread:
        meta_parts.append("[%s]" % thread)
    if logger_name:
        meta_parts.append(logger_name)
    lines = [" ".join(header_parts) + " " + " ".join(meta_parts)]
    if content:
        lines.append(content.strip())
    if stack:
        lines.append(stack.strip())
    return "\n".join(lines)


def _query_live_kibana_logs(
    service: str,
    level: str,
    keyword: str,
    range_key: str,
    limit: int = 100,
    from_ts: float = 0.0,
    to_ts: float = 0.0,
) -> Optional[List[Dict[str, Any]]]:
    if not service or service == "全部服务":
        return None
    use_custom = from_ts > 0 and to_ts >= from_ts and (to_ts - from_ts) <= 7 * 86400
    if not use_custom and range_key not in ("15m", "30m", "1h", "4h", "6h"):
        return None
    try:
        data = log_skill.query_logs(
            services=service,
            level=level if (level and level != "全部级别") else None,
            keyword=[keyword] if keyword else None,
            last=None if use_custom else range_key,
            start=datetime.fromtimestamp(from_ts, BEIJING).strftime("%Y-%m-%d %H:%M:%S") if use_custom else None,
            end=datetime.fromtimestamp(to_ts, BEIJING).strftime("%Y-%m-%d %H:%M:%S") if use_custom else None,
            limit=max(1, min(int(limit or 100), 500)),
            order="desc",
            env=settings.log_env,
        )
    except Exception:  # noqa: BLE001
        return None
    if not data.get("ok"):
        return None
    rows = data.get("rows") or []
    entries = []
    for idx, row in enumerate(rows):
        msg = redact(str(row.get("message") or "").strip())
        stack = redact(str(row.get("stack_trace") or "").strip())
        full_time = str(row.get("time") or row.get("timestamp_local") or now_iso())
        lvl = str(row.get("level") or level or "ERROR").upper()
        trace_id = redact(str(row.get("trace_id") or "").strip())
        thread = redact(str(row.get("thread") or "").strip())
        logger_name = redact(str(row.get("class") or "").strip())
        summary = (msg.splitlines()[0] if msg else (stack.splitlines()[0] if stack else "—"))[:180]
        entries.append(
            {
                "id": "live-%d" % idx,
                "signature": "",
                "time_hms_ms": _format_hms_ms(full_time),
                "full_time": full_time,
                "ts": iso_to_ts(full_time),
                "level": lvl,
                "service": service,
                "trace_id": trace_id,
                "thread": thread,
                "logger": logger_name,
                "request_path": _extract_request_path(msg, stack, logger_name),
                "summary": summary,
                "raw_log": _format_raw_log(
                    full_time, lvl, service, trace_id, thread, logger_name, msg, stack
                ),
            }
        )
    return entries


def _query_archive_logs(
    service: str,
    level: str,
    keyword: str,
    range_key: str,
    from_ts: float = 0.0,
    to_ts: float = 0.0,
    signature: str = "",
) -> Dict[str, Any]:
    conn = archive_db.read_conn()
    if conn is None:
        return {"items": [], "anchored_note": "", "services": list(KNOWN_SERVICES)}
    try:
        services_rows = conn.execute(
            "SELECT DISTINCT service FROM alerts WHERE service IS NOT NULL AND service != '' ORDER BY service"
        ).fetchall()
        services = sorted({r[0] for r in services_rows} | set(KNOWN_SERVICES))

        where = [
            "(s.kind = 'raw' OR (s.kind = 'log' AND NOT EXISTS "
            "(SELECT 1 FROM samples s2 WHERE s2.signature = s.signature AND s2.kind = 'raw')))"
        ]
        params: List[Any] = []
        if service and service != "全部服务":
            where.append("a.service = ?")
            params.append(service)
        if keyword:
            pattern = "%" + keyword.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
            where.append(
                "(s.content LIKE ? ESCAPE '\\' OR COALESCE(s.stack, '') LIKE ? ESCAPE '\\' "
                "OR COALESCE(s.logger, '') LIKE ? ESCAPE '\\' OR COALESCE(s.trace_id, '') LIKE ? ESCAPE '\\' "
                "OR COALESCE(a.title, '') LIKE ? ESCAPE '\\')"
            )
            params.extend([pattern, pattern, pattern, pattern, pattern])

        sql = (
            "SELECT s.id, s.signature, s.kind, s.content, s.log_time, s.trace_id, s.thread, "
            "s.logger, s.stack, s.first_seen, s.last_seen, s.hits, a.service, a.title, a.severity "
            "FROM samples s LEFT JOIN alerts a ON a.signature = s.signature "
            "WHERE " + " AND ".join(where) + " "
            "ORDER BY CASE WHEN s.kind = 'raw' THEN 0 ELSE 1 END, "
            "COALESCE(s.log_time, s.last_seen, s.first_seen) DESC LIMIT 600"
        )
        rows = conn.execute(sql, params).fetchall()

        all_entries = []
        for row in rows:
            content = redact(str(row["content"] or "").strip())
            stack = redact(str(row["stack"] or "").strip())
            full_time = str(row["log_time"] or row["last_seen"] or row["first_seen"] or "")
            ts = iso_to_ts(full_time)
            lvl = _infer_log_level(content[:120], default="ERROR")
            if level and level != "全部级别" and lvl != level.upper():
                continue
            svc = str(row["service"] or "unknown")
            trace_id = redact(str(row["trace_id"] or "").strip())
            thread = redact(str(row["thread"] or "").strip())
            logger_name = redact(str(row["logger"] or "").strip())
            summary = (content.splitlines()[0] if content else str(row["title"] or "—"))[:180]
            all_entries.append(
                {
                    "id": "arc-%s" % row["id"],
                    "signature": str(row["signature"] or ""),
                    "time_hms_ms": _format_hms_ms(full_time),
                    "full_time": full_time,
                    "ts": ts,
                    "level": lvl,
                    "service": svc,
                    "trace_id": trace_id,
                    "thread": thread,
                    "logger": logger_name,
                    "request_path": _extract_request_path(content, stack, logger_name),
                    "summary": summary,
                    "hits": int(row["hits"] or 1),
                    "raw_log": _format_raw_log(
                        full_time, lvl, svc, trace_id, thread, logger_name, content, stack
                    ),
                }
            )

        all_entries.sort(key=lambda item: item["ts"], reverse=True)

        anchored_note = ""
        if from_ts > 0 and to_ts >= from_ts:
            selected = [item for item in all_entries if from_ts <= item["ts"] <= to_ts]
            if not selected and signature:
                # 若精确时间窗内归档样本已被合并到更早时间戳，回退同签名样本并明确说明
                sig_only = [item for item in all_entries if item.get("signature") == signature]
                if sig_only:
                    selected = sig_only
                    anchored_note = "指定时段内无精确归档样本，已展示该告警签名对应的历史归档日志"
            if not selected and all_entries:
                # 放宽 ±2 小时兜底
                relaxed = [item for item in all_entries if (from_ts - 7200) <= item["ts"] <= (to_ts + 7200)]
                if relaxed:
                    selected = relaxed
                    anchored_note = "精确时段内无归档日志，已放宽至前后 2 小时归档记录"
        else:
            seconds = _RANGE_SECONDS.get(range_key, 0)
            if seconds > 0 and all_entries:
                now_ts = time.time()
                strict = [item for item in all_entries if item["ts"] >= now_ts - seconds]
                if strict:
                    selected = strict
                else:
                    latest_ts = all_entries[0]["ts"]
                    if latest_ts > 0:
                        start_ts = latest_ts - seconds
                        selected = [item for item in all_entries if item["ts"] >= start_ts]
                        anchored_note = "已展示归档日志（最新归档时段 %s–%s）" % (
                            datetime.fromtimestamp(start_ts, BEIJING).strftime("%H:%M"),
                            datetime.fromtimestamp(latest_ts, BEIJING).strftime("%H:%M"),
                        )
                    else:
                        selected = all_entries
            else:
                selected = all_entries

        return {"items": selected, "anchored_note": anchored_note, "services": services}
    finally:
        conn.close()


def _locate_highlight_log(
    entries: List[Dict[str, Any]],
    highlight_id: str = "",
    signature: str = "",
    highlight_time: str = "",
    highlight_text: str = "",
) -> Tuple[str, int]:
    """根据回查线索定位目标日志条目，返回 (log_id, index)；找不到返回 ("", -1)。"""
    if not entries:
        return "", -1
    if highlight_id:
        for idx, item in enumerate(entries):
            if item.get("id") == highlight_id:
                return str(item["id"]), idx

    target_ts = iso_to_ts(highlight_time) if highlight_time else 0.0
    needle = (highlight_text or "").strip().lower()

    best_idx = -1
    best_score = -1.0
    for idx, item in enumerate(entries):
        score = 0.0
        if signature and item.get("signature") == signature:
            score += 5.0
        if needle:
            hay = (str(item.get("summary") or "") + " " + str(item.get("raw_log") or "")).lower()
            if needle in hay:
                score += 4.0
        if target_ts > 0 and item.get("ts"):
            diff = abs(float(item["ts"]) - target_ts)
            if diff <= 5:
                score += 4.0
            elif diff <= 60:
                score += 2.5
            elif diff <= 300:
                score += 1.0
        if score > best_score and score >= 2.5:
            best_score = score
            best_idx = idx

    if best_idx >= 0:
        return str(entries[best_idx]["id"]), best_idx
    return "", -1


def _build_log_histogram(entries: List[Dict[str, Any]], range_key: str) -> List[Dict[str, Any]]:
    if not entries:
        return []
    valid_ts = [e["ts"] for e in entries if e.get("ts")]
    if not valid_ts:
        return []
    min_ts = min(valid_ts)
    max_ts = max(valid_ts)
    span = max(max_ts - min_ts, 60.0)
    bucket_count = 16
    if range_key == "15m" and span <= 1800:
        bucket_count = 16
    step = span / float(bucket_count)
    if step < 60 and span <= 1200:
        start_min = int(min_ts // 60) * 60
        end_min = int(max_ts // 60) * 60
        minutes = max(1, min(18, int((end_min - start_min) // 60) + 1))
        if minutes < 10:
            start_min = end_min - 15 * 60
            minutes = 16
        buckets = []
        for idx in range(minutes):
            b_start = start_min + idx * 60
            b_end = b_start + 60
            cnt = sum(1 for e in entries if b_start <= e["ts"] < b_end or (idx == minutes - 1 and e["ts"] == b_end))
            buckets.append(
                {
                    "label": datetime.fromtimestamp(b_start, BEIJING).strftime("%H:%M"),
                    "from_ts": b_start,
                    "to_ts": b_end,
                    "count": cnt,
                }
            )
        return buckets

    buckets = []
    for idx in range(bucket_count):
        b_start = min_ts + idx * step
        b_end = b_start + step
        cnt = sum(
            1
            for e in entries
            if (b_start <= e["ts"] < b_end) or (idx == bucket_count - 1 and b_start <= e["ts"] <= b_end)
        )
        fmt = "%m-%d %H:%M" if span > 86400 else "%H:%M"
        buckets.append(
            {
                "label": datetime.fromtimestamp(b_start, BEIJING).strftime(fmt),
                "from_ts": b_start,
                "to_ts": b_end,
                "count": cnt,
            }
        )
    return buckets


@router.get("/logs")
async def search_platform_logs(
    service: str = "",
    level: str = "",
    keyword: str = "",
    range_key: str = Query("15m", alias="range"),
    from_time: str = "",
    to_time: str = "",
    signature: str = "",
    highlight_id: str = "",
    highlight_time: str = "",
    highlight_text: str = "",
    auto_locate: bool = False,
    bucket_from: Optional[float] = None,
    bucket_to: Optional[float] = None,
    page: int = Query(1, ge=1),
    page_size: int = Query(10, ge=1, le=50),
    source: str = "auto",
):
    from_ts = iso_to_ts(from_time) if from_time else 0.0
    to_ts = iso_to_ts(to_time) if to_time else 0.0
    if from_ts > 0 and to_ts <= 0:
        to_ts = from_ts + 1800
    if to_ts > 0 and from_ts <= 0:
        from_ts = to_ts - 1800

    entries = None
    data_source = "archive"
    notice = ""

    if source in ("auto", "live") and service and service != "全部服务" and not settings.demo_mode:
        live = await asyncio.to_thread(
            _query_live_kibana_logs, service, level, keyword, range_key, 100, from_ts, to_ts
        )
        if live is not None and (live or source == "live"):
            entries = live
            data_source = "live"

    archive_result = await asyncio.to_thread(
        _query_archive_logs, service, level, keyword, range_key, from_ts, to_ts, signature
    )
    services = archive_result["services"]

    if entries is None:
        entries = archive_result["items"]
        data_source = "archive"
        notice = archive_result["anchored_note"]

    distribution = _build_log_histogram(entries, range_key)

    filtered = entries
    if bucket_from is not None and bucket_to is not None:
        filtered = [item for item in entries if bucket_from <= item["ts"] <= bucket_to]

    matched_id, matched_idx = _locate_highlight_log(
        filtered,
        highlight_id=highlight_id,
        signature=signature,
        highlight_time=highlight_time,
        highlight_text=highlight_text,
    )

    total = len(filtered)
    total_pages = max(1, (total + page_size - 1) // page_size)
    if auto_locate and matched_idx >= 0:
        page = (matched_idx // page_size) + 1
    page = min(page, total_pages)
    start_idx = (page - 1) * page_size
    page_items = filtered[start_idx : start_idx + page_size]

    return {
        "source": data_source,
        "notice": notice,
        "total": total,
        "all_total": len(entries),
        "page": page,
        "page_size": page_size,
        "total_pages": total_pages,
        "services": services,
        "levels": ["ERROR", "WARN", "INFO", "DEBUG"],
        "distribution": distribution,
        "items": page_items,
        "highlight_id": matched_id,
        "highlight_found": bool(matched_id),
        "applied_from": ts_to_iso(from_ts) if from_ts > 0 else "",
        "applied_to": ts_to_iso(to_ts) if to_ts > 0 else "",
        "signature": signature,
    }


# ---------- 告警规则接口 ----------


@router.get("/rules")
async def list_platform_rules(
    status: str = "all",  # all | enabled | disabled
    q: str = "",
):
    state = PatrolState()
    all_rules = _collect_all_rules(state)
    enabled_count = len([r for r in all_rules if r["enabled"]])
    disabled_count = len(all_rules) - enabled_count

    filtered = all_rules
    if status == "enabled":
        filtered = [r for r in filtered if r["enabled"]]
    elif status == "disabled":
        filtered = [r for r in filtered if not r["enabled"]]
    if q.strip():
        needle = q.strip().lower()
        filtered = [
            r
            for r in filtered
            if needle in (r.get("name") or "").lower()
            or needle in (r.get("service") or "").lower()
            or needle in (r.get("keyword") or "").lower()
        ]

    channels = load_channels()
    services = sorted(set(KNOWN_SERVICES) | {r.get("service") for r in all_rules if r.get("service") and r.get("service") != "全部服务"})

    return {
        "counts": {
            "total": len(all_rules),
            "enabled": enabled_count,
            "disabled": disabled_count,
        },
        "runtime_policy": {
            "patrol_auto_case": bool(settings.patrol_auto_case),
            "patrol_investigation_concurrency": settings.patrol_investigation_concurrency,
            "escalation": patrol_severity.escalation_policy_summary(),
            "notify_cooldown_hours": int(getattr(settings, "notify_cooldown_hours", 6) or 6),
            "notify_on_conclusion": bool(getattr(settings, "notify_on_conclusion", True)),
            "notify_rule_hits": bool(getattr(settings, "notify_rule_hits", True)),
            "notify_configured": bool(patrol_notify.configured()),
        },
        "items": filtered,
        "services": services,
        "channels": [
            {"id": ch["id"], "label": "%s · %s" % (ch.get("type"), ch.get("name")), "enabled": bool(ch.get("enabled"))}
            for ch in channels
        ],
    }


@router.post("/rules")
async def create_platform_rule(payload: RulePayload):
    name = (payload.name or "").strip()
    if not name:
        raise HTTPException(status_code=400, detail="规则名称不能为空")
    rules = _load_custom_rules()
    rule_id = "rule-log-%d" % int(time.time() * 1000)
    severity = payload.severity if payload.severity in ("严重", "警告", "提示") else "严重"
    new_rule = {
        "id": rule_id,
        "kind": "log",
        "name": name[:80],
        "service": (payload.service or "全部服务").strip(),
        "log_level": (payload.log_level or "ERROR").strip(),
        "severity": severity,
        "keyword": (payload.keyword or "").strip()[:120],
        "window_min": max(1, min(int(payload.window_min or 5), 1440)),
        "threshold": max(1, min(int(payload.threshold or 10), 10000)),
        "channel_id": (payload.channel_id or "").strip(),
        "enabled": bool(payload.enabled),
        "description": (payload.description or "").strip()[:300],
        "updated_at": now_iso(),
    }
    rules.insert(0, new_rule)
    _save_custom_rules(rules)
    return {"ok": True, "id": rule_id, "rule": new_rule}


@router.put("/rules/{rule_id}")
async def update_platform_rule(rule_id: str, payload: RulePayload):
    name = (payload.name or "").strip()
    if not name:
        raise HTTPException(status_code=400, detail="规则名称不能为空")
    severity = payload.severity if payload.severity in ("严重", "警告", "提示") else "严重"

    # 先检查是否自定义日志规则
    custom_rules = _load_custom_rules()
    for idx, item in enumerate(custom_rules):
        if item.get("id") == rule_id:
            updated = dict(item)
            updated.update(
                {
                    "name": name[:80],
                    "service": (payload.service or "全部服务").strip(),
                    "log_level": (payload.log_level or "ERROR").strip(),
                    "severity": severity,
                    "keyword": (payload.keyword or "").strip()[:120],
                    "window_min": max(1, min(int(payload.window_min or 5), 1440)),
                    "threshold": max(1, min(int(payload.threshold or 10), 10000)),
                    "channel_id": (payload.channel_id or "").strip(),
                    "enabled": bool(payload.enabled),
                    "description": (payload.description or "").strip()[:300],
                    "updated_at": now_iso(),
                }
            )
            custom_rules[idx] = updated
            _save_custom_rules(custom_rules)
            return {"ok": True, "id": rule_id, "rule": updated}

    # 检查是否 patrol_rules.json 里的 SQL 规则
    sql_ids = {str(r.get("id") or "") for r in rule_patrol.load_rules()}
    if rule_id in sql_ids:
        overrides = _load_rule_overrides()
        overrides[rule_id] = {
            "name": name[:80],
            "service": (payload.service or "roki_aio_goods").strip(),
            "log_level": (payload.log_level or "SQL对账").strip(),
            "severity": severity,
            "keyword": (payload.keyword or "").strip()[:120],
            "window_min": max(1, min(int(payload.window_min or 60), 1440)),
            "threshold": max(1, min(int(payload.threshold or 1), 10000)),
            "channel_id": (payload.channel_id or "").strip(),
            "enabled": bool(payload.enabled),
            "description": (payload.description or "").strip()[:300],
            "updated_at": now_iso(),
        }
        _save_rule_overrides(overrides)
        # 同步到 PatrolState 静默状态
        state = PatrolState()
        sig = "rule:%s" % rule_id
        if not payload.enabled:
            state.mute(sig, "规则已停用")
        else:
            state.unmute(sig)
        state.save()
        return {"ok": True, "id": rule_id, "rule": overrides[rule_id]}

    raise HTTPException(status_code=404, detail="规则不存在")


@router.delete("/rules/{rule_id}")
async def delete_platform_rule(rule_id: str):
    custom_rules = _load_custom_rules()
    remaining = [r for r in custom_rules if r.get("id") != rule_id]
    if len(remaining) == len(custom_rules):
        raise HTTPException(status_code=400, detail="内置对账规则不可删除，可将其停用")
    _save_custom_rules(remaining)
    return {"ok": True, "id": rule_id}


# ---------- 通知记录接口 ----------


@router.get("/notifications")
async def list_platform_notifications(
    hours: int = Query(24, ge=0, le=720),
    channel: str = "",
    status: str = "",
    source: str = "",
    q: str = "",
):
    raw_items = load_notifications()
    state = PatrolState()
    incidents = state.incident_payload(168)

    # 兼容历史通知记录：补齐 trigger_source 与可跳转的 signature
    enriched = []
    for raw in raw_items:
        if not isinstance(raw, dict):
            continue
        item = dict(raw)
        if not item.get("trigger_source"):
            item["trigger_source"] = "渠道测试" if item.get("service") == "alert-platform" else "历史通知记录"
        if not item.get("signature") and item.get("service") != "alert-platform":
            for inc in incidents:
                if inc.get("service") == item.get("service"):
                    disp = _display_title(inc)
                    if disp == item.get("alert_title") or (disp[:10] and disp[:10] in (item.get("alert_title") or "")):
                        item["signature"] = inc.get("signature") or ""
                        break
        enriched.append(item)

    if hours > 0:
        cutoff = time.time() - hours * 3600
        in_window = [item for item in enriched if iso_to_ts(item.get("sent_at")) >= cutoff]
    else:
        in_window = list(enriched)

    auto_stats = _compute_auto_notify_stats(in_window, hours=0)
    kpis = {
        "sent": len([x for x in in_window if x.get("status") == "已发送"]),
        "failed": len([x for x in in_window if x.get("status") == "发送失败"]),
        "pending": len([x for x in in_window if x.get("status") == "待发送"]),
        "auto_attempts": auto_stats["attempts"],
        "auto_sent": auto_stats["sent"],
        "auto_success_rate": auto_stats["success_rate"],
        "auto_success_rate_label": auto_stats["success_rate_label"],
    }

    filtered = in_window
    if channel and channel != "全部渠道":
        filtered = [x for x in filtered if x.get("channel_type") == channel]
    if status and status != "全部状态":
        filtered = [x for x in filtered if x.get("status") == status]
    if source and source != "全部来源":
        filtered = [x for x in filtered if x.get("trigger_source") == source]
    if q.strip():
        needle = q.strip().lower()
        filtered = [
            x
            for x in filtered
            if needle in (x.get("alert_title") or "").lower()
            or needle in (x.get("service") or "").lower()
            or needle in (x.get("recipient") or "").lower()
            or needle in (x.get("trigger_source") or "").lower()
            or needle in (x.get("error") or "").lower()
        ]

    channel_types = sorted({"企业微信", "邮件", "Webhook", "钉钉"} | {x.get("channel_type") for x in enriched if x.get("channel_type")})
    trigger_sources = sorted(
        {"自动巡检告警", "AI 排查结论", "人工深度排查结论", "人工手动推送", "失败重试", "渠道测试"}
        | {x.get("trigger_source") for x in enriched if x.get("trigger_source")}
    )

    return {
        "kpis": kpis,
        "auto_stats": auto_stats,
        "items": filtered,
        "channel_types": channel_types,
        "trigger_sources": trigger_sources,
    }


@router.post("/notifications/{record_id}/retry")
async def retry_notification(record_id: str):
    items = load_notifications()
    target = next((x for x in items if x.get("id") == record_id), None)
    if not target:
        raise HTTPException(status_code=404, detail="通知记录不存在")
    channels = load_channels()
    channel = next((c for c in channels if c.get("id") == target.get("channel_id")), None)
    if not channel:
        channel = next((c for c in channels if c.get("name") == target.get("recipient")), None)
    if not channel:
        if target.get("channel_type") == "邮件":
            return {"ok": False, "developing": True, "message": "邮件发送功能开发中"}
        raise HTTPException(status_code=400, detail="关联的通知渠道不存在，请先在系统设置中配置")
    res = await asyncio.to_thread(
        send_via_channel,
        channel,
        target.get("alert_title") or "告警重发",
        target.get("service") or "—",
        target.get("severity") or "警告",
        target.get("trigger_time") or _format_hms(now_iso()),
        target.get("preview_text") or "",
        signature=str(target.get("signature") or ""),
        case_id=str(target.get("case_id") or ""),
        trigger_source="失败重试",
    )
    if target.get("signature") and not res.get("developing"):
        _append_human_action(
            str(target["signature"]),
            "值班运维",
            "重发失败通知",
            res.get("message") or ("重发成功" if res.get("ok") else "重发失败"),
            tone="green" if res.get("ok") else "red",
        )
    return res


# ---------- 系统设置：通知渠道 ----------


@router.get("/settings/channels")
async def get_settings_channels():
    return {"items": [_public_channel(ch) for ch in load_channels()]}


@router.post("/settings/channels")
async def create_settings_channel(payload: ChannelPayload):
    name = (payload.name or "").strip()
    if not name:
        raise HTTPException(status_code=400, detail="渠道名称不能为空")
    channels = load_channels()
    ch_id = "ch-%d" % int(time.time() * 1000)
    item = {
        "id": ch_id,
        "name": name[:60],
        "type": payload.type if payload.type in ("企业微信", "钉钉", "Webhook", "邮件") else "企业微信",
        "webhook_url": (payload.webhook_url or "").strip(),
        "secret": (payload.secret or "").strip(),
        "email": (payload.email or "").strip(),
        "enabled": bool(payload.enabled),
        "last_test_ok": None,
        "last_test_at": None,
        "last_test_msg": "",
    }
    channels.append(item)
    save_channels(channels)
    return {"ok": True, "channel": _public_channel(item)}


@router.put("/settings/channels/{channel_id}")
async def update_settings_channel(channel_id: str, payload: ChannelPayload):
    name = (payload.name or "").strip()
    if not name:
        raise HTTPException(status_code=400, detail="渠道名称不能为空")
    channels = load_channels()
    for idx, item in enumerate(channels):
        if item.get("id") == channel_id:
            updated = dict(item)
            updated["name"] = name[:60]
            updated["type"] = payload.type if payload.type in ("企业微信", "钉钉", "Webhook", "邮件") else updated.get("type", "企业微信")
            if payload.webhook_url is not None:
                raw_url = payload.webhook_url.strip()
                if not raw_url.startswith("•"):
                    updated["webhook_url"] = raw_url
            if payload.secret is not None:
                raw_sec = payload.secret.strip()
                if not raw_sec.startswith("•"):
                    updated["secret"] = raw_sec
            if payload.email is not None:
                updated["email"] = payload.email.strip()
            updated["enabled"] = bool(payload.enabled)
            channels[idx] = updated
            save_channels(channels)
            return {"ok": True, "channel": _public_channel(updated)}
    raise HTTPException(status_code=404, detail="通知渠道不存在")


@router.delete("/settings/channels/{channel_id}")
async def delete_settings_channel(channel_id: str):
    channels = load_channels()
    if len(channels) <= 1:
        raise HTTPException(status_code=400, detail="至少保留一个通知渠道")
    remaining = [c for c in channels if c.get("id") != channel_id]
    if len(remaining) == len(channels):
        raise HTTPException(status_code=404, detail="通知渠道不存在")
    save_channels(remaining)
    return {"ok": True}


@router.post("/settings/channels/test-draft")
async def test_draft_channel(payload: ChannelPayload):
    channel = {
        "id": "draft",
        "name": (payload.name or "测试渠道").strip(),
        "type": payload.type or "企业微信",
        "webhook_url": (payload.webhook_url or "").strip(),
        "secret": (payload.secret or "").strip(),
        "email": (payload.email or "").strip(),
    }
    return await asyncio.to_thread(
        send_via_channel,
        channel,
        "AI 值守工作台 · 测试通知",
        "alert-platform",
        "提示",
        _format_hms(now_iso()),
        "这是一条来自智诊 AI 值守平台的连通性测试消息。",
        trigger_source="渠道测试",
    )


@router.post("/settings/channels/{channel_id}/test")
async def test_settings_channel(channel_id: str, payload: Optional[ChannelPayload] = None):
    channels = load_channels()
    target_idx = next((i for i, c in enumerate(channels) if c.get("id") == channel_id), None)
    if target_idx is None:
        raise HTTPException(status_code=404, detail="通知渠道不存在")

    channel = dict(channels[target_idx])
    if payload is not None:
        if payload.name:
            channel["name"] = payload.name.strip()
        if payload.type:
            channel["type"] = payload.type
        if payload.webhook_url is not None and not payload.webhook_url.strip().startswith("•"):
            channel["webhook_url"] = payload.webhook_url.strip()
        if payload.secret is not None and not payload.secret.strip().startswith("•"):
            channel["secret"] = payload.secret.strip()
        if payload.email is not None:
            channel["email"] = payload.email.strip()

    result = await asyncio.to_thread(
        send_via_channel,
        channel,
        "AI 值守工作台 · 测试通知",
        "alert-platform",
        "提示",
        _format_hms(now_iso()),
        "这是一条来自智诊 AI 值守平台的连通性测试消息。",
        trigger_source="渠道测试",
    )
    if not result.get("developing"):
        channels[target_idx]["last_test_ok"] = bool(result.get("ok"))
        channels[target_idx]["last_test_at"] = now_iso()
        channels[target_idx]["last_test_msg"] = result.get("message") or ""
        save_channels(channels)
    return result


# ---------- 系统设置：日志数据源 ----------


@router.get("/settings/datasources")
async def get_settings_datasources():
    stats = archive_query.stats()
    try:
        log_meta = log_skill.list_services(env=settings.log_env)
    except Exception as exc:  # noqa: BLE001
        log_meta = {"ok": False, "url": "", "services": {}, "error": str(exc)}
    try:
        repo_meta = repo_skill.list_repos()
    except Exception as exc:  # noqa: BLE001
        repo_meta = {"ok": False, "mirror_dir": "", "total": 0, "mirrored": 0, "repos": [], "token_configured": False, "error": str(exc)}
    try:
        db_meta = db_skill.get_info(env=settings.db_env)
        db_env_info = (db_meta.get("envs") or [{}])[0] if db_meta.get("ok") else {}
    except Exception as exc:  # noqa: BLE001
        db_env_info = {"error": str(exc)}

    return {
        "items": [
            {
                "id": "ds-kibana-logs",
                "target": "logs",
                "name": "Kibana 只读日志源",
                "type": "内置 skill · log-query",
                "env": settings.log_env,
                "env_label": _env_label(settings.log_env),
                "endpoint": log_meta.get("url") or "未配置",
                "window": settings.patrol_log_window,
                "slice_min": settings.patrol_log_slice_min,
                "limit": settings.patrol_log_limit,
                "services": log_patrol.effective_services(list((log_meta.get("services") or {}).keys()) or None),
                "status": "已启用" if log_meta.get("ok") else "配置异常",
            },
            {
                "id": "ds-git-repos",
                "target": "repos",
                "name": "内网 GitLab 线上代码镜像",
                "type": "内置 skill · repo-sync",
                "env": "prod",
                "env_label": "线上分支只读镜像",
                "endpoint": repo_meta.get("mirror_dir") or "data/repos",
                "total": repo_meta.get("total") or 0,
                "mirrored": repo_meta.get("mirrored") or 0,
                "token_configured": bool(repo_meta.get("token_configured")),
                "repos": repo_meta.get("repos") or [],
                "status": "已启用" if repo_meta.get("token_configured") else "待填 Token",
            },
            {
                "id": "ds-mysql-readonly",
                "target": "database",
                "name": "生产 MySQL 只读库",
                "type": "内置 skill · db-readonly",
                "env": settings.db_env,
                "env_label": _env_label(settings.db_env),
                "endpoint": "%s:%s/%s"
                % (
                    db_env_info.get("host") or "未配置",
                    db_env_info.get("port") or 3306,
                    db_env_info.get("database") or "",
                ),
                "user": db_env_info.get("user") or "",
                "readonly_enforced": True,
                "password_configured": bool(db_env_info.get("password_configured")),
                "status": "已启用" if db_env_info.get("password_configured") else "待填密码",
            },
            {
                "id": "ds-archive-sqlite",
                "target": "archive",
                "name": "本地 SQLite 归档库",
                "type": "SQLite WAL",
                "env": "local",
                "env_label": "本地归档",
                "endpoint": stats.get("db_path") or str(settings.archive_db),
                "db_bytes": stats.get("db_bytes") or 0,
                "runs": stats.get("runs") or 0,
                "alerts": stats.get("alerts") or 0,
                "samples": stats.get("samples") or 0,
                "cases": stats.get("cases") or 0,
                "latest_time": stats.get("alerts_to") or stats.get("runs_to") or "",
                "status": "已启用",
            },
        ]
    }


@router.post("/settings/datasources/test")
async def test_settings_datasource(target: str = Query("logs")):
    """测试内置三大数据源（logs / repos / database / all）的实时连通性。"""
    kind = (target or "logs").strip().lower()
    if kind == "logs":
        try:
            data = await asyncio.to_thread(log_skill.test_connection, settings.log_env)
        except Exception as exc:  # noqa: BLE001
            data = {"ok": False, "error": str(exc), "latency_ms": 0}
        if data.get("ok"):
            services = data.get("services") or []
            return {
                "ok": True,
                "target": "logs",
                "latency_ms": data.get("latency_ms", 0),
                "services": services,
                "message": "Kibana 连通正常，发现 %d 个日志服务，%d 个字段（%d ms）"
                % (len(services), int(data.get("fields_discovered") or 0), int(data.get("latency_ms") or 0)),
            }
        return {
            "ok": False,
            "target": "logs",
            "latency_ms": data.get("latency_ms", 0),
            "message": "Kibana 连接失败：%s" % redact(str(data.get("error") or "无法连接 Kibana"))[:180],
        }

    if kind == "repos":
        try:
            data = await asyncio.to_thread(repo_skill.test_connection)
        except Exception as exc:  # noqa: BLE001
            data = {"ok": False, "error": str(exc), "latency_ms": 0}
        if data.get("ok"):
            return {
                "ok": True,
                "target": "repos",
                "latency_ms": data.get("latency_ms", 0),
                "repo": data.get("repo"),
                "branch": data.get("branch"),
                "commit_short": data.get("remote_commit_short"),
                "message": "GitLab 连通正常（%s %s@%s，%d ms）"
                % (data.get("repo"), data.get("branch"), data.get("remote_commit_short"), int(data.get("latency_ms") or 0)),
            }
        return {
            "ok": False,
            "target": "repos",
            "latency_ms": data.get("latency_ms", 0),
            "message": "GitLab 连接失败：%s" % redact(str(data.get("error") or "无法连接 GitLab"))[:180],
        }

    if kind == "database":
        try:
            data = await asyncio.to_thread(db_skill.test_connection, settings.db_env)
        except Exception as exc:  # noqa: BLE001
            data = {"ok": False, "error": str(exc), "latency_ms": 0}
        if data.get("ok"):
            return {
                "ok": True,
                "target": "database",
                "latency_ms": data.get("latency_ms", 0),
                "database": data.get("database"),
                "transaction_read_only": data.get("transaction_read_only"),
                "message": "MySQL 只读库连通正常（%s，只读会话=%s，%d ms）"
                % (data.get("database"), "开启" if data.get("transaction_read_only") else "否", int(data.get("latency_ms") or 0)),
            }
        return {
            "ok": False,
            "target": "database",
            "latency_ms": data.get("latency_ms", 0),
            "message": "MySQL 连接失败：%s" % redact(str(data.get("error") or "无法连接数据库"))[:180],
        }

    if kind == "all":
        res_logs, res_repos, res_db = await asyncio.gather(
            test_settings_datasource("logs"),
            test_settings_datasource("repos"),
            test_settings_datasource("database"),
        )
        all_ok = bool(res_logs.get("ok") and res_repos.get("ok") and res_db.get("ok"))
        return {
            "ok": all_ok,
            "target": "all",
            "results": {"logs": res_logs, "repos": res_repos, "database": res_db},
            "message": "三路数据源全部连通正常" if all_ok else "部分数据源连接异常，请查看明细",
        }

    raise HTTPException(status_code=400, detail="未知测试目标，可选: logs / repos / database / all")


@router.post("/settings/repos/sync")
async def sync_settings_repos(repo: str = Query("all")):
    """手动触发内网 GitLab 线上分支镜像同步。"""
    if settings.demo_mode:
        raise HTTPException(status_code=503, detail="演示模式不支持同步代码仓库")
    try:
        res = await asyncio.to_thread(repo_skill.sync_repos, repo)
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=500, detail="同步异常: %s" % exc)
    return res


# ---------- 系统设置：值守开关、巡检频率、监控范围与通知策略 ----------


@router.get("/settings/general")
async def get_general_settings():
    saved = read_json(_pfile("general_settings.json"), {})
    if not isinstance(saved, dict):
        saved = {}
    all_services = list(log_patrol._DEFAULT_SERVICES)
    for s in log_patrol._SERVICES_CACHE.get("services") or []:
        if s not in all_services:
            all_services.append(s)
    eff_services = log_patrol.effective_services(all_services)
    state = PatrolState()
    sql_rules = rule_patrol.load_rules()
    overrides = _load_rule_overrides()
    sql_enabled = sum(
        1
        for raw in sql_rules
        if (overrides.get(str(raw.get("id") or "")) or {}).get("enabled", not state.is_muted("rule:%s" % raw.get("id")))
    )
    custom_rules = _load_custom_rules()
    log_enabled = len([r for r in custom_rules if r.get("enabled")])
    webhook_channels = enabled_webhook_channels()

    sched = patrol_scheduler.get_schedule_info()
    return {
        "env": settings.log_env,
        "env_label": saved.get("env_label") or _env_label(settings.log_env),
        "patrol_enabled": bool(settings.patrol_enabled),
        "patrol_running": patrol_engine.is_running(),
        "scheduler_active": patrol_scheduler.is_scheduler_active(),
        "patrol_schedule_mode": sched["mode"],
        "patrol_schedule_slots": sched["slots"],
        "next_run_at": sched["next_run_at"],
        "patrol_interval_min": int(settings.patrol_interval_min),
        "patrol_rule_interval_min": int(settings.patrol_rule_interval_min),
        "patrol_log_window": str(settings.patrol_log_window),
        "patrol_log_slice_min": int(settings.patrol_log_slice_min),
        "patrol_auto_case": bool(settings.patrol_auto_case),
        "patrol_investigation_concurrency": settings.patrol_investigation_concurrency,
        "patrol_auto_sync_repos": bool(settings.patrol_auto_sync_repos),
        "monitored_services": list(settings.monitored_services) if settings.monitored_services else eff_services,
        "all_services": all_services,
        "notify_cooldown_hours": int(getattr(settings, "notify_cooldown_hours", 6) or 6),
        "notify_on_conclusion": bool(getattr(settings, "notify_on_conclusion", True)),
        "notify_rule_hits": bool(getattr(settings, "notify_rule_hits", True)),
        "realtime_refresh_sec": int(saved.get("realtime_refresh_sec") or 30),
        "model_smart": settings.model_smart,
        "llm_ready": bool(settings.deepseek_api_key and patrol_runtime.orchestrator is not None),
        "demo_mode": bool(settings.demo_mode),
        # 运行端实际读取的生效配置核对
        "runtime_effective": {
            "scheduler_active": patrol_scheduler.is_scheduler_active(),
            "patrol_enabled": bool(settings.patrol_enabled),
            "patrol_schedule_mode": sched["mode"],
            "patrol_schedule_slots": sched["slots"],
            "next_run_at": sched["next_run_at"],
            "patrol_interval_min": int(settings.patrol_interval_min),
            "patrol_rule_interval_min": int(settings.patrol_rule_interval_min),
            "patrol_log_window": str(settings.patrol_log_window),
            "patrol_log_slice_min": int(settings.patrol_log_slice_min),
            "patrol_auto_sync_repos": bool(settings.patrol_auto_sync_repos),
            "effective_services": eff_services,
            "sql_rules_enabled": sql_enabled,
            "sql_rules_total": len(sql_rules),
            "log_rules_enabled": log_enabled,
            "log_rules_total": len(custom_rules),
            "patrol_auto_case": bool(settings.patrol_auto_case),
            "patrol_investigation_concurrency": settings.patrol_investigation_concurrency,
            "auto_investigate_policy": "新告警类型全部安排排查，级别用于排序。重复告警复用诊断或按新证据补查。恢复复发时新建案卷。",
            "alert_auto_max_retries": int(settings.alert_auto_max_retries),
            "alert_auto_retry_min": int(settings.alert_auto_retry_min),
            "alert_resolve_after_min": int(settings.alert_resolve_after_min),
            "escalation_policy": patrol_severity.escalation_policy_summary()["text"],
            "notify_configured": bool(patrol_notify.configured()),
            "notify_channels_ready": len(webhook_channels) + (1 if settings.dingtalk_webhook else 0),
            "notify_cooldown_hours": int(getattr(settings, "notify_cooldown_hours", 6) or 6),
            "notify_on_conclusion": bool(getattr(settings, "notify_on_conclusion", True)),
            "notify_rule_hits": bool(getattr(settings, "notify_rule_hits", True)),
            "config_file": str(_pfile("general_settings.json")),
        },
    }


@router.put("/settings/general")
async def update_general_settings(payload: GeneralSettingsPayload):
    saved = read_json(_pfile("general_settings.json"), {})
    if not isinstance(saved, dict):
        saved = {}
    if payload.env_label is not None and payload.env_label.strip():
        saved["env_label"] = payload.env_label.strip()[:30]
    if payload.patrol_enabled is not None:
        val = bool(payload.patrol_enabled)
        saved["patrol_enabled"] = val
        settings.patrol_enabled = val
    if payload.patrol_schedule_mode in ("fixed_slots", "interval"):
        saved["patrol_schedule_mode"] = payload.patrol_schedule_mode
        settings.patrol_schedule_mode = payload.patrol_schedule_mode
    if payload.patrol_interval_min is not None:
        val = max(1, min(int(payload.patrol_interval_min), 1440))
        saved["patrol_interval_min"] = val
        settings.patrol_interval_min = val
    if payload.patrol_rule_interval_min is not None:
        val = max(1, min(int(payload.patrol_rule_interval_min), 1440))
        saved["patrol_rule_interval_min"] = val
        settings.patrol_rule_interval_min = val
    if payload.patrol_log_window is not None and payload.patrol_log_window.strip():
        val = payload.patrol_log_window.strip()
        saved["patrol_log_window"] = val
        settings.patrol_log_window = val
    if payload.patrol_log_slice_min is not None:
        val = max(0, min(int(payload.patrol_log_slice_min), 1440))
        saved["patrol_log_slice_min"] = val
        settings.patrol_log_slice_min = val
    if payload.patrol_auto_case is not None:
        saved["patrol_auto_case"] = bool(payload.patrol_auto_case)
        settings.patrol_auto_case = bool(payload.patrol_auto_case)
    if payload.patrol_auto_sync_repos is not None:
        saved["patrol_auto_sync_repos"] = bool(payload.patrol_auto_sync_repos)
        settings.patrol_auto_sync_repos = bool(payload.patrol_auto_sync_repos)
    if payload.monitored_services is not None:
        cleaned = [str(s).strip() for s in payload.monitored_services if str(s).strip()]
        saved["monitored_services"] = cleaned
        settings.monitored_services = cleaned
    if payload.notify_cooldown_hours is not None:
        val = max(1, min(int(payload.notify_cooldown_hours), 72))
        saved["notify_cooldown_hours"] = val
        settings.notify_cooldown_hours = val
    if payload.notify_on_conclusion is not None:
        saved["notify_on_conclusion"] = bool(payload.notify_on_conclusion)
        settings.notify_on_conclusion = bool(payload.notify_on_conclusion)
    if payload.notify_rule_hits is not None:
        saved["notify_rule_hits"] = bool(payload.notify_rule_hits)
        settings.notify_rule_hits = bool(payload.notify_rule_hits)
    if payload.realtime_refresh_sec is not None:
        saved["realtime_refresh_sec"] = max(10, min(int(payload.realtime_refresh_sec), 600))
    atomic_write_json(_pfile("general_settings.json"), saved)
    await patrol_scheduler.sync_scheduler()
    return {"ok": True, "settings": await get_general_settings()}
