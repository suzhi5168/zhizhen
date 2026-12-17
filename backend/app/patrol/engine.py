import asyncio
import hashlib
import json
import logging
import time

from .. import alert_lifecycle
from ..config import settings
from ..evidence import attach_alert_samples as _attach_alert_samples, safe_excerpt
from ..redact import redact
from ..runtime_log import record_metric
from ..tools.skills import ensure_repo_fresh
from . import log_patrol, matcher, notify, receipts, rule_patrol, runtime, severity, triage
from .state import PatrolState
from .util import iso_to_ts, mean, now_iso, read_json

logger = logging.getLogger(__name__)

_lock = asyncio.Lock()
_state = {"pending": False, "running": False, "last_error": "", "execution_id": ""}
_auto_case_tasks = {}
_auto_case_slots = None

# 兼容旧调用方；重复告警现在由 alert_lifecycle 按连续问题管理。
AUTO_CASE_ONCE_ONLY = False
NOTIFY_COOLDOWN_HOURS = 6
AI_MATCH_LIMIT = 3


def _load_custom_log_rules():
    path = settings.data_dir / "platform" / "alert_rules.json"
    data = read_json(path, [])
    if not isinstance(data, list):
        return []
    return [r for r in data if isinstance(r, dict) and r.get("enabled")]


def _match_custom_log_rule(group, rules):
    service = str(group.get("service") or "")
    count = int(group.get("count") or 0)
    hay = (
        str(group.get("title") or "")
        + " "
        + str(group.get("sample") or "")
        + " "
        + " ".join(group.get("stack_head") or [])
    ).lower()
    for rule in rules or []:
        r_svc = str(rule.get("service") or "全部服务")
        if r_svc and r_svc != "全部服务" and r_svc != service:
            continue
        kw = str(rule.get("keyword") or "").strip().lower()
        if kw and kw not in hay:
            continue
        thr = max(1, int(rule.get("threshold") or 1))
        if count < thr:
            continue
        return rule
    return None


def is_running():
    return bool(_state["pending"] or _state["running"] or _lock.locked())


def last_error():
    return _state.get("last_error") or ""


def _set_error(message):
    if message:
        _state["last_error"] = redact(message)[:500]


def set_last_error(message):
    _set_error(message)


def _incident_id(signature):
    digest = hashlib.sha1(("%s|%s" % (signature, time.time())).encode("utf-8")).hexdigest()[:8]
    return "inc-%s-%s" % (signature[:6], digest)


def _baseline(counts):
    if not counts:
        return 0
    return int(round(mean(counts)))


def _build_question(incident):
    lines = [
        "【值守自动排查】%s" % incident.get("title"),
        "定级：%s；原因：%s"
        % (incident.get("severity"), "；".join(incident.get("reasons") or [])),
        "服务：%s" % (incident.get("service") or "未知"),
        "签名：%s" % incident.get("signature"),
        "本轮条数：%s；基线：%s" % (incident.get("count"), incident.get("baseline")),
        "时间窗口：%s ~ %s" % (incident.get("first_seen"), incident.get("last_seen")),
        "样本消息：%s" % (incident.get("sample") or ""),
    ]
    if incident.get("ai_category") or incident.get("ai_reason"):
        lines.append(
            "AI 研判：%s；%s；需要研发处理：%s"
            % (
                incident.get("ai_category") or "未分类",
                incident.get("ai_reason") or "",
                incident.get("actionable"),
            )
        )
    rows = incident.get("rows") or []
    if rows:
        lines.append("规则返回样本：%s" % json.dumps(rows[:3], ensure_ascii=False))
    if incident.get("action"):
        lines.append("建议处置：%s" % incident.get("action"))
    if incident.get("kind") == "rule":
        from .rule_patrol import load_rules  # 局部导入，避免循环依赖

        rule_id = str(incident.get("signature") or "").replace("rule:", "", 1)
        for rule in load_rules() or []:
            if rule.get("id") == rule_id:
                # 样本行为原文；同时给出原 SQL，排查 Agent 可自己重跑拿到真实单号。
                lines.append("规则 SQL（库 %s）：%s" % (rule.get("db") or "默认", rule.get("sql")))
                break
        lines.append(
            "建议先看：按规则 SQL 复核结果行，再查对应服务的日志与相关表数据，确认是否与历史排查记录同根因。"
        )
    else:
        lines.append(
            "建议先看：按签名和时间窗口查该服务 ERROR 日志与 TraceId，确认调用链入口；再核对相关业务表与最近发布变更。"
        )
    return safe_excerpt("\n".join(lines), 3000)


def _build_deep_question(incident, sig_meta=None, previous_case=None):
    """人工点击「深度排查一次」时构造的完整上下文，强制覆盖线上分支代码、生产只读库、日志与知识库。"""
    base = _build_question(incident)
    extra = [
        "",
        "【深度排查专项要求】",
        "本次为人工发起的深度排查（无视历史排查记录，须重新核查线上全链路）：",
        "1. 线上代码核查：用 search_code 与 read_file 定位对应服务线上分支镜像中的实际业务代码与精确文件行号。",
        "2. 生产库只读核查：用 db_tables / db_desc / db_query 查相关业务表真实数据，确认实际影响条数与业务边界。",
        "3. 线上日志核查：用 query_logs 查完整异常堆栈、TraceId 与上下游关联报错。",
        "4. 知识库与历史记录核查：用 search_knowledge / search_cases 检索已有口径与历史根因。",
        "5. 业务风险评估：明确已知影响范围、风险等级（高风险/中风险/低风险/证据不足）、判断依据与待确认项。",
    ]
    if sig_meta and isinstance(sig_meta, dict):
        counts = [c for c in (sig_meta.get("counts") or []) if isinstance(c, dict) and int(c.get("count") or 0) > 0]
        if counts:
            extra.append("历史触发统计：累计触发 %d 轮，最近计数 %s 条。" % (len(counts), sig_meta.get("last_count") or incident.get("count") or 0))
    if incident.get("escalation_reason"):
        extra.append("高频升级记录：%s" % incident.get("escalation_reason"))
    if previous_case and isinstance(previous_case, dict):
        prev_cid = previous_case.get("id") or ""
        prev_concl = redact(str(previous_case.get("conclusion") or ""))[:300]
        prev_gaps = []
        for eg in previous_case.get("evidence") or []:
            if isinstance(eg, dict):
                for g in eg.get("gaps") or []:
                    if g and len(prev_gaps) < 6:
                        prev_gaps.append(redact(str(g))[:160])
        extra.append("上次排查参考（案卷 %s，状态 %s）：%s" % (prev_cid, previous_case.get("status") or "", prev_concl or "无结论"))
        if prev_gaps:
            extra.append("上次遗留待确认缺口（本次请重点补查）：\n- " + "\n- ".join(prev_gaps))
    return safe_excerpt(base + "\n" + "\n".join(extra), 5500)


async def _finish_case(case, incident, trigger_source="AI 排查结论"):
    """自动排查或人工深度排查跑完后推一条结论；同步更新告警通知状态。"""
    try:
        if settings.patrol_auto_sync_repos:
            svc = str((incident or {}).get("service") or "").strip()
            if svc:
                sync_res = await asyncio.to_thread(ensure_repo_fresh, svc, 300)
                if not sync_res.get("skipped"):
                    first = (sync_res.get("results") or [{}])[0] if isinstance(sync_res.get("results"), list) else {}
                    case.emit(
                        "repo_sync",
                        {
                            "repo": svc,
                            "ok": bool(sync_res.get("ok")),
                            "branch": first.get("branch") or "",
                            "commit_short": first.get("commit_short") or "",
                            "error": sync_res.get("error") or first.get("error") or "",
                        },
                    )
        if runtime.orchestrator is not None:
            try:
                await runtime.orchestrator.run(case)
            finally:
                if runtime.store is not None:
                    runtime.store.save(case)
    except Exception as exc:  # noqa: BLE001
        _set_error("自动排查异常: %s" % exc)
        if case.status in ("created", "running"):
            case.status = "error"
            case.conclusion = safe_excerpt(exc, 300)
            case.emit("error", {"message": case.conclusion})
    if not getattr(settings, "notify_on_conclusion", True):
        return
    if not notify.configured():
        return
    try:
        result = await asyncio.to_thread(notify.notify_case_conclusion, case, incident, trigger_source)
        signature = str(incident.get("signature") or getattr(case, "alert_signature", "") or "")
        if signature and result.get("configured"):
            try:
                st = PatrolState()
                st.set_notified(
                    signature,
                    status="已发送" if result.get("ok") else "发送失败",
                    error="" if result.get("ok") else (result.get("error") or "推送失败"),
                )
                inc = st.incident_by_signature(signature)
                if inc is not None:
                    if result.get("ok"):
                        inc["notified"] = True
                    inc["last_notify_status"] = "已发送" if result.get("ok") else "发送失败"
                    inc["last_notify_error"] = "" if result.get("ok") else (result.get("error") or "")
                    inc["last_notify_at"] = now_iso()
                    st.upsert_incident(inc)
                st.save()
            except Exception:  # noqa: BLE001
                pass
        if not result.get("ok") and result.get("error"):
            _set_error("排查结论推送失败: %s" % result.get("error"))
    except Exception as exc:  # noqa: BLE001
        _set_error("排查结论推送异常: %s" % exc)


def _queue_auto_case(case, incident):
    global _auto_case_slots
    if case.id in _auto_case_tasks:
        return
    if not _auto_case_tasks:
        _auto_case_slots = asyncio.Semaphore(settings.patrol_investigation_concurrency)
    slots = _auto_case_slots

    async def run():
        async with slots:
            if case.status != "created":
                return
            case.status = "running"
            runtime.store.save(case)
            await _finish_case(case, incident)

    task = asyncio.create_task(run())
    _auto_case_tasks[case.id] = task
    task.add_done_callback(lambda _: _auto_case_tasks.pop(case.id, None))


def resume_auto_cases():
    if settings.demo_mode or runtime.store is None or runtime.orchestrator is None:
        return
    state = PatrolState()
    for case in sorted(runtime.store.cases.values(), key=lambda item: item.id):
        if case.status != "created" or case.source != "patrol" or case.trigger_type != "auto" or not case.alert_signature:
            continue
        signature = case.alert_signature
        incident = state.incident_by_signature(signature) or {"signature": signature}
        _queue_auto_case(case, dict(incident))


def _ai_reason(ai):
    return "AI 研判：%s，%s" % (
        ai.get("category") or "未分类",
        ai.get("reason") or "未给出原因",
    )


def _public_record(item):
    """matched_record 保持原有 path / title 结构，候选命中行只在 AI 输入里用。"""
    if not item:
        return None
    return {"path": item.get("path") or "", "title": item.get("title") or ""}


def _apply_ai(severity_value, reasons, ai, count=0):
    """按 AI 结论调整定级；返回 (severity, downgraded, upgraded)。"""
    if not ai or not ai.get("category"):
        return severity_value, False, False
    actionable = ai.get("actionable")
    if severity_value == "严重" and actionable is False:
        reasons.append(_ai_reason(ai))
        return "一般", True, False
    if (
        severity_value == "一般"
        and int(count or 0) >= 3
        and ai.get("category") in ("系统故障", "第三方故障")
        and actionable is not False
    ):
        reasons.append(_ai_reason(ai))
        return "严重", False, True
    return severity_value, False, False


def _log_incident(group, state, log_complete, ai=None, candidates=None, ai_failed=False, custom_rules=None):
    signature = group.get("signature")
    muted = state.is_muted(signature)
    sig_meta = state.get_signature(signature)
    baseline_counts = state.previous_counts(signature, severity.BASELINE_ROUNDS)
    matched = None
    if not muted:
        if ai_failed:
            # 大模型不可用时退回纯规则：使用收紧后的最佳候选。
            if candidates:
                matched = candidates[0]
        elif ai:
            index = ai.get("matched")
            if isinstance(index, int) and 1 <= index <= len(candidates or []):
                matched = candidates[index - 1]
    text = "%s %s %s" % (
        group.get("service") or "",
        group.get("title") or "",
        group.get("sample") or "",
    )
    severity_value, reasons = severity.evaluate(
        kind="log",
        count=group.get("count"),
        baseline_counts=baseline_counts,
        is_new=sig_meta is None,
        muted=muted,
        mute_reason=state.mute_reason(signature),
        text=text,
        new_min=settings.patrol_new_min,
    )
    matched_custom_rule = None if muted else _match_custom_log_rule(group, custom_rules)
    if matched_custom_rule:
        r_sev = str(matched_custom_rule.get("severity") or "")
        if r_sev == "严重" and severity_value != "严重":
            severity_value = "严重"
        reasons.append("命中自定义日志规则《%s》" % (matched_custom_rule.get("name") or matched_custom_rule.get("id")))
    if group.get("count_estimated"):
        reasons.append(
            "服务日志被截断，条数按样本 %s 条估算" % (group.get("sample_count") or 0)
        )
    for code in group.get("alert_codes") or []:
        reasons.append("命中告警码 %s" % code)
    if not log_complete:
        reasons.append("部分服务日志查询不完整，条数可能偏少")
    downgraded = upgraded = False
    if not muted and ai:
        severity_value, downgraded, upgraded = _apply_ai(
            severity_value, reasons, ai, group.get("count") or 0
        )
        if severity_value == "严重" and ai.get("actionable") is True:
            if not any(reason.startswith("AI 研判：") for reason in reasons):
                reasons.append(_ai_reason(ai))
    noise = severity.known_noise(text + " " + " ".join(group.get("stack_head") or []))
    if not muted and noise and severity_value == "严重":
        severity_value = "一般"
        reasons = [reason for reason in reasons if not str(reason).startswith("AI 研判：")]
        reasons.append("命中客户端断开或已知日志噪声（%s），不按严重处理" % noise)

    # 相同告警高频触发自动提升等级
    seen_iso = group.get("last_seen") or now_iso()
    freq = state.frequency_stats(
        signature,
        window_min=severity.HIGH_FREQ_WINDOW_MIN,
        current_count=group.get("count") or 0,
        current_ts=iso_to_ts(seen_iso),
    )
    base_level = severity.map_base_level(
        severity_value,
        kind="log",
        actionable=(ai.get("actionable") if ai else None),
        count=group.get("count") or 0,
    )
    spike = severity.is_spike(group.get("count"), baseline_counts)
    existing_case_id = (sig_meta or {}).get("case_id")
    is_baseline_steady = bool(
        sig_meta
        and sig_meta.get("baseline")
        and not spike
        and severity_value == "一般"
        and not existing_case_id
        and not matched_custom_rule
        and (ai.get("actionable") if ai else None) is not True
    )
    esc = severity.evaluate_frequency_escalation(
        base_level=base_level,
        recent_1h_rounds=freq["recent_1h_rounds"],
        recent_1h_hits=freq["recent_1h_hits"],
        total_hit_rounds=freq["total_rounds"],
        muted=muted,
        is_noise=bool(noise),
        actionable=(ai.get("actionable") if ai else None),
        ai_category=(ai.get("category") if ai else None),
        is_baseline_steady=is_baseline_steady,
    )
    if esc["escalated"]:
        severity_value = esc["patrol_severity"]
        reasons.append(esc["reason"])

    status = "已静默" if muted else ("已知问题" if matched else "新问题")
    existing = state.incident_by_signature(signature)
    matched = _public_record(matched)
    ai_category = ai.get("category") if ai else None
    ai_reason = ai.get("reason") if ai else None
    actionable = ai.get("actionable") if ai else None
    final_case_id = existing_case_id or (existing or {}).get("case_id")
    incident = {
        "id": (existing or {}).get("id") or _incident_id(signature),
        "kind": "log",
        "title": redact(group.get("title") or signature),
        "service": group.get("service") or "",
        "signature": signature,
        "count": group.get("count") or 0,
        "count_estimated": bool(group.get("count_estimated")),
        "sample_count": int(group.get("sample_count") or 0),
        "baseline": _baseline(baseline_counts),
        "severity": severity_value,
        "base_level": esc["base_level"],
        "escalated": esc["escalated"],
        "escalation_reason": esc["reason"],
        "escalated_at": ((existing or {}).get("escalated_at") or now_iso()) if esc["escalated"] else None,
        "alert_rounds": freq["total_rounds"],
        "repeat_count": freq["repeat_count"],
        "reasons": reasons,
        "status": status,
        "sample": group.get("sample") or "",
        "rows": [],
        "first_seen": group.get("first_seen") or now_iso(),
        "last_seen": seen_iso,
        "matched_record": matched,
        "case_id": final_case_id,
        "case_history": list((sig_meta or {}).get("case_history") or (existing or {}).get("case_history") or []),
        "conclusion_reused": bool(final_case_id and freq["total_rounds"] > 1),
        "notified": False,
        "channel_id": str((matched_custom_rule or {}).get("channel_id") or ""),
        "matched_rule_id": str((matched_custom_rule or {}).get("id") or ""),
        "action": None,
        "ai_category": ai_category,
        "ai_reason": redact(ai_reason)[:200] if ai_reason else None,
        "actionable": actionable,
    }
    saved = state.upsert_incident(incident)
    sig_saved = state.record_signature(
        signature,
        group.get("service"),
        group.get("exception_class"),
        group.get("title"),
        group.get("count") or 0,
        seen_iso,
    )
    if ai:
        sig_saved["ai_triaged_at"] = now_iso()
    sig_saved["alert_rounds"] = freq["total_rounds"]
    sig_saved["repeat_count"] = freq["repeat_count"]
    sig_saved["escalated"] = esc["escalated"]
    sig_saved["escalation_reason"] = esc["reason"]
    state.set_signature_match(signature, matched)
    return saved, downgraded, upgraded


def _rule_incident(item, state):
    signature = item.get("signature")
    muted = state.is_muted(signature)
    sig_meta = state.get_signature(signature)
    matched = None
    if not muted:
        matched = matcher.find(
            {
                "service": item.get("service"),
                "exception_class": "",
                "message": item.get("description") or item.get("title"),
                "keywords": item.get("keywords") or [],
                "source_records": item.get("source_records") or [],
            }
        )
    severity_value, reasons = severity.evaluate(
        kind="rule",
        count=item.get("count"),
        rule_severity=item.get("rule_severity"),
        muted=muted,
        mute_reason=state.mute_reason(signature),
    )
    seen_iso = now_iso()
    freq = state.frequency_stats(
        signature,
        window_min=severity.HIGH_FREQ_WINDOW_MIN,
        current_count=item.get("count") or 0,
        current_ts=iso_to_ts(seen_iso),
    )
    base_level = severity.map_base_level(severity_value, kind="rule", count=item.get("count") or 0)
    esc = severity.evaluate_frequency_escalation(
        base_level=base_level,
        recent_1h_rounds=freq["recent_1h_rounds"],
        recent_1h_hits=freq["recent_1h_hits"],
        total_hit_rounds=freq["total_rounds"],
        muted=muted,
        is_noise=False,
        is_baseline_steady=False,
    )
    if esc["escalated"]:
        severity_value = esc["patrol_severity"]
        reasons.append(esc["reason"])

    status = "已知问题" if matched else ("已静默" if muted else "新问题")
    matched = _public_record(matched)
    if muted:
        status = "已静默"
    existing = state.incident_by_signature(signature)
    final_case_id = (sig_meta or {}).get("case_id") or (existing or {}).get("case_id")
    incident = {
        "id": (existing or {}).get("id") or _incident_id(signature),
        "kind": "rule",
        "title": redact(item.get("title") or signature),
        "service": item.get("service") or "",
        "signature": signature,
        "count": item.get("count") or 0,
        "count_estimated": False,
        "sample_count": int(item.get("count") or 0),
        "baseline": item.get("baseline") or 0,
        "severity": severity_value,
        "base_level": esc["base_level"],
        "escalated": esc["escalated"],
        "escalation_reason": esc["reason"],
        "escalated_at": ((existing or {}).get("escalated_at") or seen_iso) if esc["escalated"] else None,
        "alert_rounds": freq["total_rounds"],
        "repeat_count": freq["repeat_count"],
        "reasons": reasons,
        "status": status,
        "sample": item.get("sample") or "",
        "rows": item.get("rows") or [],
        "first_seen": (existing or {}).get("first_seen") or seen_iso,
        "last_seen": seen_iso,
        "matched_record": matched,
        "case_id": final_case_id,
        "case_history": list((sig_meta or {}).get("case_history") or (existing or {}).get("case_history") or []),
        "conclusion_reused": bool(final_case_id and freq["total_rounds"] > 1),
        "notified": False,
        "channel_id": str(item.get("channel_id") or ""),
        "matched_rule_id": str(item.get("rule_id") or ""),
        "action": redact(item.get("action")) if item.get("action") else None,
        "ai_category": None,
        "ai_reason": None,
        "actionable": None,
    }
    saved = state.upsert_incident(incident)
    sig_saved = state.record_signature(
        signature,
        item.get("service"),
        "",
        item.get("title"),
        item.get("count") or 0,
        seen_iso,
    )
    sig_saved["alert_rounds"] = freq["total_rounds"]
    sig_saved["repeat_count"] = freq["repeat_count"]
    sig_saved["escalated"] = esc["escalated"]
    sig_saved["escalation_reason"] = esc["reason"]
    state.set_signature_match(signature, matched)
    return saved


def _ai_candidate_groups(groups, state):
    selected = []
    for group in groups:
        signature = group.get("signature")
        if state.is_muted(signature):
            continue
        is_new = state.get_signature(signature) is None
        baseline_counts = state.previous_counts(signature, severity.BASELINE_ROUNDS)
        spike = severity.is_spike(group.get("count"), baseline_counts)
        text = "%s %s %s" % (
            group.get("service") or "",
            group.get("title") or "",
            group.get("sample") or "",
        )
        fund = bool(severity.fund_hits(text))
        if is_new or spike or fund:
            selected.append(group)
    selected.sort(key=lambda item: (-(item.get("count") or 0), item.get("signature") or ""))
    return selected[: settings.patrol_ai_triage_limit]


def _match_info(group):
    return {
        "service": group.get("service"),
        "exception_class": group.get("exception_class"),
        "message": group.get("sample") or group.get("title"),
        "alert_codes": group.get("alert_codes") or [],
        "logger_class": group.get("logger_class") or "",
    }


async def _prepare_ai(groups, state):
    """选出新签名 / 突增 / 资金类关键词的签名，交给快速模型一次研判。"""
    selected = _ai_candidate_groups(groups, state)
    if not selected:
        return {}, {}, 0, ""
    candidate_lists = await asyncio.gather(
        *[asyncio.to_thread(matcher.candidates, _match_info(group), AI_MATCH_LIMIT) for group in selected]
    )
    entries = []
    candidate_map = {}
    for index, group in enumerate(selected):
        found = candidate_lists[index] if index < len(candidate_lists) else []
        signature = group.get("signature")
        candidate_map[signature] = found
        entries.append(
            {
                "i": index + 1,
                "signature": signature,
                "service": group.get("service"),
                "title": group.get("title"),
                "count": group.get("count") or 0,
                "count_estimated": bool(group.get("count_estimated")),
                "samples": group.get("samples") or [group.get("sample")],
                "stack": group.get("stack_head") or [],
                "candidates": found,
            }
        )

    llm = getattr(runtime.orchestrator, "llm", None)
    parsed, error = await triage.judge(entries, llm, settings.model_fast)
    judgements = {}
    for entry in entries:
        raw = parsed.get(entry["i"])
        if not raw:
            continue
        matched = None
        index = raw.get("matched")
        candidates = entry.get("candidates") or []
        if isinstance(index, int) and 1 <= index <= len(candidates):
            matched = candidates[index - 1]
        judgements[entry["signature"]] = {
            "category": raw.get("category"),
            "actionable": raw.get("actionable"),
            "reason": raw.get("reason"),
            "matched": index if matched else None,
            "matched_record": matched,
        }
    if error:
        return {}, candidate_map, 0, error
    if len(judgements) < len(entries):
        error = "AI 研判缺少 %d 个签名的结果，缺的按纯规则处理" % (len(entries) - len(judgements))
    return judgements, candidate_map, len(judgements), error


async def _run_baseline(state):
    result = await asyncio.to_thread(log_patrol.learn_baseline)
    notes = list(result.get("notes") or [])
    count = 0
    for item in result.get("signatures") or []:
        signature = item.get("signature")
        if not signature:
            continue
        state.record_baseline_signature(
            signature,
            item.get("service"),
            item.get("exception_class"),
            item.get("title"),
            item.get("last_seen") or item.get("first_seen"),
        )
        count += 1
    if not result.get("ok"):
        state.save()
        notes.append("基线学习未完成：至少一个服务查询失败，下轮会重试")
        return {"ok": False, "count": count, "notes": notes}
    state.mark_baseline(count)
    state.save()
    notes.append(
        "基线学习完成：%s 个签名（%s ~ %s）"
        % (count, result.get("from") or "", result.get("to") or "")
    )
    return {"ok": True, "count": count, "notes": notes}


async def _execute(mode):
    exec_started = time.monotonic()
    execution_id, started_at = receipts.begin(mode)
    _state["execution_id"] = execution_id
    logger.info("开始执行巡检: mode=%s, window=%s, slice_min=%d", mode, settings.patrol_log_window, settings.patrol_log_slice_min)
    state = PatrolState()
    incidents = []
    notes = []
    log_complete = True
    log_total = log_fetched = 0
    log_truncated = False
    covered_services = set()
    checked_rules = set()
    auto_cases = 0
    reused_cases = 0
    ai_checked = 0
    ai_downgraded = 0
    ai_upgraded = 0
    noise_downgraded = 0
    ai_failed = False

    if mode in ("all", "logs", "manual"):
        if not state.has_baseline():
            baseline = await _run_baseline(state)
            notes.extend(baseline.get("notes") or [])
        result = await asyncio.to_thread(
            log_patrol.collect, settings.patrol_log_window, settings.patrol_log_limit
        )
        notes.extend(result.get("notes") or [])
        log_complete = bool(result.get("complete"))
        log_total = int(result.get("total") or 0)
        log_fetched = int(result.get("fetched") or 0)
        log_truncated = bool(result.get("truncated"))
        covered_services = {item["service"] for item in result.get("services") or []
                            if item.get("ok") and not item.get("partial") and not item.get("truncated")}
        groups = result.get("groups") or []
        judgements, candidate_map, ai_checked, ai_error = await _prepare_ai(groups, state)
        if ai_error:
            notes.append(ai_error)
            ai_failed = not judgements
        custom_rules = _load_custom_log_rules()
        log_signatures = set()
        for group in groups:
            log_signatures.add(group.get("signature"))
            saved, downgraded, upgraded = _log_incident(
                group,
                state,
                log_complete,
                ai=judgements.get(group.get("signature")),
                candidates=candidate_map.get(group.get("signature")) or [],
                ai_failed=ai_failed,
                custom_rules=custom_rules,
            )
            saved["collection_partial"] = not log_complete
            incidents.append(saved)
            if downgraded:
                ai_downgraded += 1
            if upgraded:
                ai_upgraded += 1
            if any(
                str(reason).startswith("命中客户端断开")
                for reason in (saved.get("reasons") or [])
            ):
                noise_downgraded += 1
        if ai_checked:
            notes.append(
                "AI 研判：检查 %d 个签名，降级 %d 条，升级 %d 条"
                % (ai_checked, ai_downgraded, ai_upgraded)
            )
        if result.get("ok"):
            state.record_zero_round(started_at, log_signatures)

    if mode in ("all", "rules", "manual"):
        rules = await asyncio.to_thread(rule_patrol.collect, state, mode == "manual")
        checked_rules = set(rules.get("complete_signatures") or [])
        notes.extend(rules.get("notes") or [])
        for item in rules.get("items") or []:
            incidents.append(_rule_incident(item, state))

    samples_by_signature = {
        str(item.get("signature") or ""): state.raw_samples_for(item)
        for item in incidents if item.get("signature")
    }
    case_hints = {
        str(item.get("signature") or ""): str(item.get("case_id") or (state.get_signature(item.get("signature")) or {}).get("case_id") or "")
        for item in incidents if item.get("signature")
    }
    try:
        plans = alert_lifecycle.record_round(
            incidents,
            started_at,
            samples_by_signature,
            case_hints=case_hints,
            coverage=(covered_services, checked_rules),
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning("告警生命周期记录失败: %s", exc)
        notes.append("告警生命周期记录失败，本轮沿用旧的去重规则")
        plans = {}

    # 自动排查：同一连续问题复用已有诊断，失败后有限重试，恢复后再次出现才新建案卷。
    if settings.patrol_auto_case:
        observed = {item["signature"] for item in incidents}
        candidates = list(incidents)
        for signature in plans.keys() - observed:
            item = state.incident_by_signature(signature) or {"signature": signature, "title": signature}
            candidates.append(dict(item))
        candidates.sort(
            key=lambda item: (
                {"紧急": 0, "严重": 1}.get(item.get("severity"), 2),
                0 if item.get("kind") == "rule" else 1,
            )
        )
        scheduled = set()
        for incident in candidates:
            signature = incident.get("signature")
            if not signature or signature in scheduled or state.is_muted(signature) or incident.get("severity") == "忽略":
                continue
            plan = plans.get(signature)
            if plan is None:
                if state.has_auto_case(signature):
                    continue
                plan = {"action": "create_case", "episode_no": 1, "previous_case_id": ""}
            if plan.get("action") == "reuse":
                case_id = str(plan.get("case_id") or "")
                if case_id:
                    state.set_signature_case(signature, case_id, started_at, trigger_type="auto")
                    incident["case_id"] = case_id
                    incident["conclusion_reused"] = bool(plan.get("reused"))
                    if plan.get("diagnosis_id"):
                        incident["diagnosis_id"] = plan["diagnosis_id"]
                    incident["case_history"] = list((state.get_signature(signature) or {}).get("case_history") or [])
                    state.upsert_incident(incident)
                    reused_cases += 1
                continue
            if plan.get("action") == "historical":
                continue
            if runtime.store is None or runtime.orchestrator is None:
                notes.append("未开自动排查：大模型或案卷存储未就绪")
                break
            action = str(plan.get("action") or "create_case")
            if action == "retry":
                case = runtime.store.get(plan.get("case_id"))
                if case is None:
                    continue
                if signature in observed:
                    case.question = _build_question(incident)
                case.status = "created"
                case.source = "patrol"
                case.trigger_type = "auto"
                case.conclusion = ""
                case.report = ""
                case.report_title = ""
                case.notification_brief = ""
                case.chat_summary = {}
                case.repair_context = ""
                case.investigation_evidence = []
                case.diagnosis_status = ""
                case.current_run_id = ""
            elif action == "create_case":
                question = _build_question(incident)
                case = runtime.store.create(question)
                case.source = "patrol"
                case.trigger_type = "auto"
                case.alert_signature = signature
                case.series_id = signature
                case.episode_no = int(plan.get("episode_no") or 1)
                case.previous_case_id = str(plan.get("previous_case_id") or "")
            else:
                continue
            case.alert_signature = signature
            samples = state.raw_samples_for(incident)
            if samples or action == "create_case":
                _attach_alert_samples(case, samples, incident.get("service"))
            alert_lifecycle.activate_case(case, plan)
            runtime.store.save(case)
            case_started = now_iso()
            if action == "create_case":
                state.set_signature_case(signature, case.id, case_started, trigger_type="auto")
            incident["case_id"] = case.id
            incident["conclusion_reused"] = False
            incident["case_history"] = list((state.get_signature(signature) or {}).get("case_history") or [])
            saved = state.upsert_incident(incident) if signature in observed else incident
            _queue_auto_case(case, dict(saved))
            scheduled.add(signature)
            notes.append("%s %s（%s）" % ("已安排自动补查" if action == "retry" else "已安排自动排查", case.id, (incident.get("title") or "")[:40]))
            auto_cases += 1

    # 告警推送：推紧急、严重及启用中的对账规则命中；同一签名按配置的冷却时长限频。
    cooldown_hours = max(1, int(getattr(settings, "notify_cooldown_hours", NOTIFY_COOLDOWN_HOURS) or NOTIFY_COOLDOWN_HOURS))
    notify_rules = bool(getattr(settings, "notify_rule_hits", True))
    for incident in incidents:
        severity_value = incident.get("severity")
        if severity_value == "忽略" or incident.get("status") == "已静默":
            continue
        is_rule_notify = incident.get("kind") == "rule" and notify_rules
        if severity_value not in ("严重", "紧急") and not is_rule_notify:
            continue
        signature = incident.get("signature")
        if state.notified_recent(signature, cooldown_hours):
            continue
        if not notify.configured():
            continue
        push = await asyncio.to_thread(notify.notify_incident, incident)
        if push.get("ok"):
            incident["notified"] = True
            incident["last_notify_status"] = "已发送"
            incident["last_notify_error"] = ""
            incident["last_notify_at"] = now_iso()
            state.set_notified(signature, status="已发送")
            state.upsert_incident(incident)
        elif push.get("configured"):
            err_msg = str(push.get("error") or "推送失败")[:160]
            incident["last_notify_status"] = "发送失败"
            incident["last_notify_error"] = err_msg
            incident["last_notify_at"] = now_iso()
            state.set_notified(signature, status="发送失败", error=err_msg)
            state.upsert_incident(incident)
            notes.append("告警通知发送失败：%s" % err_msg)

    severe_count = len([item for item in incidents if item.get("severity") in ("严重", "紧急")])
    scanned_logs = mode in ("all", "logs", "manual")
    if scanned_logs:
        errors = log_total
        signatures = sum(item.get("kind") == "log" for item in incidents)
    else:
        errors = state.last_errors()
        signatures = int(state.last_run().get("signatures") or 0)

    summary = {
        "t": started_at,
        "errors": errors,
        "signatures": signatures,
        "severe": severe_count,
        "complete": log_complete,
        "log_fetched": log_fetched,
        "log_truncated": log_truncated,
        "notes": [redact(note) for note in notes[:20]],
        "kinds": mode,
        "auto_cases": auto_cases,
        "reused_cases": reused_cases,
        "incidents": len(incidents),
        "ai_checked": ai_checked,
        "ai_downgraded": ai_downgraded,
        "ai_upgraded": ai_upgraded,
        "noise_downgraded": noise_downgraded,
    }
    state.add_run(summary)
    archive_error = state.save()
    if archive_error:
        notes.append("归档库写入失败：%s" % archive_error)
    _state["last_error"] = archive_error or ""
    duration_ms = round((time.monotonic() - exec_started) * 1000.0, 1)
    logger.info(
        "巡检完成: mode=%s, duration_ms=%.1f, errors=%d, signatures=%d, severe=%d, ai_checked=%d, auto_cases=%d, complete=%s",
        mode,
        duration_ms,
        errors,
        signatures,
        severe_count,
        ai_checked,
        auto_cases,
        summary["complete"],
    )
    record_metric(
        "patrol_run",
        mode=mode,
        duration_ms=duration_ms,
        errors=errors,
        signatures=signatures,
        severe=severe_count,
        incidents=len(incidents),
        ai_checked=ai_checked,
        ai_downgraded=ai_downgraded,
        ai_upgraded=ai_upgraded,
        noise_downgraded=noise_downgraded,
        auto_cases=auto_cases,
        complete=bool(summary["complete"]),
        archive_error=archive_error or None,
    )
    result = {
        "ok": not archive_error and log_complete,
        "started_at": started_at,
        "status": "done" if not archive_error and log_complete else "partial",
        "archive_error": archive_error or "",
        "mode": mode,
        "errors": errors,
        "signatures": signatures,
        "severe": severe_count,
        "incidents": len(incidents),
        "auto_cases": auto_cases,
        "reused_cases": reused_cases,
        "complete": log_complete,
        "log_fetched": log_fetched,
        "log_truncated": log_truncated,
        "ai_checked": ai_checked,
        "ai_downgraded": ai_downgraded,
        "ai_upgraded": ai_upgraded,
        "noise_downgraded": noise_downgraded,
        "notes": [redact(note) for note in notes],
    }
    receipts.finish(execution_id, result["status"], result, archive_error)
    _state["execution_id"] = ""
    return result


async def trigger_run(mode="all"):
    """接口触发：立即后台跑一轮；正在跑时返回 started=false。"""
    if is_running():
        return {"started": False, "reason": "巡检正在进行中"}
    _state["pending"] = True

    async def runner():
        try:
            async with _lock:
                _state["pending"] = False
                if _state["running"]:
                    return
                _state["running"] = True
                try:
                    await _execute(mode)
                finally:
                    _state["running"] = False
        except Exception as exc:  # noqa: BLE001
            _state["pending"] = False
            _state["running"] = False
            _set_error("巡检异常: %s" % exc)
            receipts.finish(_state.get("execution_id"), "error", {"mode": mode}, _state["last_error"])
            _state["execution_id"] = ""
            try:
                fallback = PatrolState()
                fallback.add_run(
                    {
                        "t": now_iso(),
                        "errors": 0,
                        "signatures": 0,
                        "severe": 0,
                        "complete": False,
                        "notes": [_state["last_error"]],
                        "kinds": mode,
                        "error": _state["last_error"],
                    }
                )
                fallback.save()
            except Exception:  # noqa: BLE001
                pass

    asyncio.create_task(runner())
    return {"started": True}


async def trigger_bootstrap():
    """接口触发：先学习基线，再正常巡检一轮。"""
    if is_running():
        return {"started": False, "reason": "巡检正在进行中"}
    _state["pending"] = True

    async def runner():
        try:
            async with _lock:
                _state["pending"] = False
                if _state["running"]:
                    return
                _state["running"] = True
                try:
                    state = PatrolState()
                    await _run_baseline(state)
                    await _execute("all")
                finally:
                    _state["running"] = False
        except Exception as exc:  # noqa: BLE001
            _state["pending"] = False
            _state["running"] = False
            _set_error("基线学习异常: %s" % exc)

    asyncio.create_task(runner())
    return {"started": True}


async def run_once(mode="all"):
    """调度器调用：串行执行，正在跑时直接跳过。"""
    if is_running():
        return {"ok": False, "skipped": True, "reason": "巡检正在进行中"}
    async with _lock:
        if _state["running"]:
            return {"ok": False, "skipped": True, "reason": "巡检正在进行中"}
        _state["running"] = True
        try:
            return await _execute(mode)
        except Exception as exc:  # noqa: BLE001
            _set_error("巡检异常: %s" % exc)
            receipts.finish(_state.get("execution_id"), "error", {"mode": mode}, _state["last_error"])
            _state["execution_id"] = ""
            try:
                fallback = PatrolState()
                fallback.add_run(
                    {
                        "t": now_iso(),
                        "errors": 0,
                        "signatures": 0,
                        "severe": 0,
                        "complete": False,
                        "notes": [_state["last_error"]],
                        "kinds": mode,
                        "error": _state["last_error"],
                    }
                )
                fallback.save()
            except Exception:  # noqa: BLE001
                pass
            return {"ok": False, "error": _state["last_error"]}
        finally:
            _state["running"] = False


async def trigger_deep_investigation(signature, incident_snapshot=None, samples=None, previous_case=None):
    """人工触发一次深度排查（无视是否排查过）：联合线上分支代码、生产只读库、日志和知识库重查。"""
    if settings.demo_mode:
        return {"ok": False, "code": 503, "error": "演示模式只读，不支持发起深度排查"}
    if runtime.store is None or runtime.orchestrator is None:
        return {
            "ok": False,
            "code": 503,
            "error": "大模型未配置（DEEPSEEK_API_KEY 为空）或案卷存储未就绪，无法发起深度排查",
        }

    state = PatrolState()
    incident = state.incident_by_signature(signature)
    if incident is None:
        if isinstance(incident_snapshot, dict) and incident_snapshot:
            incident = dict(incident_snapshot)
        else:
            return {"ok": False, "code": 404, "error": "告警事件不存在"}
    else:
        incident = dict(incident)

    try:
        plan = alert_lifecycle.plan_manual(signature)
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "code": 500, "error": "告警生命周期读取失败：%s" % exc}
    if plan.get("action") == "blocked":
        return {
            "ok": False,
            "code": 409,
            "case_id": plan.get("case_id"),
            "error": "该告警已有排查任务正在执行（案卷 %s）" % plan.get("case_id"),
        }

    sig_meta = state.get_signature(signature) or {}
    previous_id = str(plan.get("previous_case_id") or "")
    if plan.get("action") == "reuse":
        case = runtime.store.get(plan.get("case_id"))
        if case is None:
            return {"ok": False, "code": 404, "error": "当前连续案卷不存在"}
        previous_case = case.to_dict()
    elif previous_id and (not isinstance(previous_case, dict) or previous_case.get("id") != previous_id):
        old_case = runtime.store.get(previous_id)
        previous_case = old_case.to_dict() if old_case is not None else previous_case
    question = _build_deep_question(
        incident,
        sig_meta=sig_meta,
        previous_case=previous_case,
    )
    if plan.get("action") == "reuse":
        case.question = question
        case.source = "manual_deep"
        case.trigger_type = "manual_deep"
        case.status = "created"
        case.conclusion = ""
        case.report = ""
        case.report_title = ""
        case.notification_brief = ""
        case.repair_context = ""
        case.chat_summary = {}
        case.investigation_evidence = []
        case.diagnosis_status = ""
        case.current_run_id = ""
        case.current_diagnosis_id = ""
        previous_episode_case = previous_id or str(case.previous_case_id or "")
    else:
        case = runtime.store.create(question)
        case.source = "manual_deep"
        case.trigger_type = "manual_deep"
        case.series_id = signature
        case.episode_no = int(plan.get("episode_no") or 1)
        case.previous_case_id = previous_id
        previous_episode_case = previous_id
    case.alert_signature = signature
    _attach_alert_samples(case, samples or [], incident.get("service"))
    alert_lifecycle.activate_case(case, plan)
    case.emit(
        "deep_triggered",
        {
            "signature": signature,
            "previous_case_id": previous_episode_case,
            "episode_no": int(getattr(case, "episode_no", 1) or 1),
            "message": "人工触发深度排查（线上分支代码、生产只读库、线上日志与知识库）",
        },
    )
    runtime.store.save(case)

    started = now_iso()
    if plan.get("action") == "create_case":
        state.set_signature_case(signature, case.id, started, trigger_type="manual_deep")
    incident["case_id"] = case.id
    incident["conclusion_reused"] = False
    incident["case_history"] = list((state.get_signature(signature) or {}).get("case_history") or [])
    saved = state.upsert_incident(incident)
    state.save()

    try:
        asyncio.create_task(_finish_case(case, dict(saved), trigger_source="人工深度排查结论"))
    except Exception as exc:  # noqa: BLE001
        _set_error("人工深度排查任务启动失败: %s" % exc)
        return {"ok": False, "code": 500, "error": "深度排查任务启动失败：%s" % exc}

    return {
        "ok": True,
        "case_id": case.id,
        "signature": signature,
        "started_at": started,
        "trigger_type": "manual_deep",
        "episode_no": int(getattr(case, "episode_no", 1) or 1),
        "reused_case": plan.get("action") == "reuse",
    }
