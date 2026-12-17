import base64
import hashlib
import hmac
import json
import time
import urllib.parse
import urllib.request

from ..config import settings
from ..redact import redact


def configured():
    if settings.dingtalk_webhook:
        return True
    try:
        from ..platform_api import enabled_webhook_channels

        return bool(enabled_webhook_channels())
    except Exception:  # noqa: BLE001
        return False


def _signed_url():
    url = settings.dingtalk_webhook
    secret = settings.dingtalk_secret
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


def send_markdown(title, text):
    """发钉钉群机器人 markdown；未配置 webhook 时静默返回，不报错。"""
    if not configured():
        return {"ok": False, "configured": False, "error": ""}
    payload = {
        "msgtype": "markdown",
        "markdown": {"title": redact(title)[:80], "text": redact(text)[:4000]},
    }
    try:
        request = urllib.request.Request(
            _signed_url(),
            data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(request, timeout=10) as response:
            body = response.read().decode("utf-8", errors="ignore")
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "configured": True, "error": redact(str(exc))[:300]}
    try:
        data = json.loads(body)
    except Exception:  # noqa: BLE001
        data = {}
    if data.get("errcode") not in (0, None):
        return {
            "ok": False,
            "configured": True,
            "error": redact(str(data.get("errmsg") or body))[:300],
        }
    return {"ok": True, "configured": True, "error": ""}


def _short_time(value):
    text = str(value or "").replace("T", " ")
    return text[:19]


def _view_url(case_id="", signature=""):
    if signature:
        return "%s/#event/%s" % (settings.public_base_url, urllib.parse.quote(str(signature), safe=""))
    if case_id:
        return "%s/#case=%s" % (settings.public_base_url, case_id)
    return settings.public_base_url


def _resolve_target_channels(preferred_channel_id=""):
    try:
        from ..platform_api import enabled_webhook_channels, load_channels

        if preferred_channel_id:
            for ch in load_channels():
                if (
                    ch.get("id") == preferred_channel_id
                    and ch.get("enabled")
                    and ch.get("type") != "邮件"
                    and (ch.get("webhook_url") or "").strip()
                ):
                    return [ch]
        return enabled_webhook_channels()
    except Exception:  # noqa: BLE001
        return []


def _dispatch_message(
    title,
    text,
    service="",
    severity="警告",
    trigger_time="",
    signature="",
    case_id="",
    trigger_source="自动巡检告警",
    preferred_channel_id="",
    subject_prefix="AIO 值守告警",
):
    channels = _resolve_target_channels(preferred_channel_id)
    if channels:
        try:
            from ..platform_api import send_via_channel

            last_res = {"ok": False, "configured": True, "error": ""}
            for ch in channels:
                r = send_via_channel(
                    ch,
                    title,
                    service or "未知",
                    severity,
                    trigger_time,
                    text,
                    signature=signature,
                    case_id=case_id,
                    trigger_source=trigger_source,
                )
                if r.get("ok"):
                    last_res = {"ok": True, "configured": True, "error": ""}
                elif not last_res.get("ok"):
                    last_res = {
                        "ok": False,
                        "configured": True,
                        "error": r.get("message") or "发送失败",
                    }
            return last_res
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "configured": True, "error": redact(str(exc))[:300]}

    if settings.dingtalk_webhook:
        start = time.monotonic()
        res = send_markdown("%s：%s" % (subject_prefix, title), text)
        latency = max(1, int((time.monotonic() - start) * 1000))
        try:
            from ..platform_api import record_notification

            record_notification(
                alert_title=title,
                service=service or "未知",
                severity=severity,
                channel_type="钉钉",
                recipient="钉钉告警群",
                status="已发送" if res.get("ok") else "发送失败",
                latency_ms=latency,
                trigger_time=trigger_time,
                preview_text=text,
                error=res.get("error") or "",
                signature=signature,
                case_id=case_id,
                trigger_source=trigger_source,
            )
        except Exception:  # noqa: BLE001
            pass
        return res

    return {"ok": False, "configured": False, "error": ""}


def notify_incident(incident):
    severity = incident.get("severity") or ""
    title = incident.get("title") or "未命名事件"
    signature = str(incident.get("signature") or "")
    repeat_count = int(incident.get("repeat_count") or 0)
    lines = [
        "### 【%s】%s" % (severity, redact(title)),
        "- 影响：服务 %s；本轮 %s 条%s；时间窗口 %s ~ %s"
        % (
            incident.get("service") or "未知",
            incident.get("count") or 0,
            ("（已重复 %d 次）" % repeat_count) if repeat_count > 0 else "",
            _short_time(incident.get("first_seen")),
            _short_time(incident.get("last_seen")),
        ),
    ]
    if incident.get("escalation_reason"):
        lines.append("- 等级提升：%s" % redact(str(incident.get("escalation_reason"))))
    record = incident.get("matched_record")
    if record and record.get("title"):
        lines.append("- 已知问题：上次排查《%s》" % redact(record.get("title")))
    case_id = incident.get("case_id")
    if case_id:
        lines.append("- 自动排查：已关联案卷 %s" % case_id)
    lines.append("- 查看详情：%s" % _view_url(case_id or "", signature))
    text = "\n".join(lines)
    try:
        from ..platform_api import _format_hms, _map_level

        level = _map_level(incident)
        trig_time = _format_hms(incident.get("last_seen"))
    except Exception:  # noqa: BLE001
        level = severity if severity in ("紧急", "严重", "警告", "提示") else "严重"
        trig_time = _short_time(incident.get("last_seen"))
    return _dispatch_message(
        title=title,
        text=text,
        service=incident.get("service") or "未知",
        severity=level,
        trigger_time=trig_time,
        signature=signature,
        case_id=str(case_id or ""),
        trigger_source="自动巡检告警",
        preferred_channel_id=str(incident.get("channel_id") or ""),
        subject_prefix="AIO 值守告警",
    )


def conclusion_from_case(case):
    conclusion = (case.conclusion or "").strip()
    if conclusion:
        return conclusion[:500]
    report = (case.report or "").strip()
    if not report:
        return ""
    lines = report.splitlines()
    collected = []
    inside = False
    for line in lines:
        stripped = line.strip()
        if stripped.startswith("## "):
            if inside:
                break
            if "结论" in stripped:
                inside = True
                continue
        if inside:
            collected.append(line)
    return "\n".join(collected).strip()[:500]


def notify_case_conclusion(case, incident, trigger_source="AI 排查结论"):
    conclusion = conclusion_from_case(case)
    if not conclusion:
        conclusion = "排查已结束，未提取到结论段，请查看案卷详情。"
    title = incident.get("title") or "自动排查"
    signature = str(incident.get("signature") or getattr(case, "alert_signature", "") or "")
    risk = getattr(case, "risk_assessment", None) or {}
    lines = [
        "### 【%s】%s" % (trigger_source, redact(title)),
        "- 案卷：%s（状态：%s）" % (case.id, case.status),
    ]
    if isinstance(risk, dict) and risk.get("level"):
        lines.append("- 风险评估：%s（%s）" % (risk.get("level"), redact(str(risk.get("impact_scope") or ""))[:120]))
    lines.append("- 查看详情：%s" % _view_url(case.id, signature))
    lines.append("")
    lines.append(redact(conclusion))
    text = "\n".join(lines)
    try:
        from ..platform_api import _format_hms, _map_level

        level = _map_level(incident)
        trig_time = _format_hms(incident.get("last_seen"))
    except Exception:  # noqa: BLE001
        level = "严重"
        trig_time = _short_time(incident.get("last_seen"))
    return _dispatch_message(
        title=title,
        text=text,
        service=incident.get("service") or "未知",
        severity=level,
        trigger_time=trig_time,
        signature=signature,
        case_id=str(case.id or ""),
        trigger_source=trigger_source,
        preferred_channel_id=str(incident.get("channel_id") or ""),
        subject_prefix="AIO 值守排查结论",
    )
