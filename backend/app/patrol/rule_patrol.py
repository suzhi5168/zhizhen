import json
import time

from ..config import settings
from ..redact import redact, redact_obj
from ..tools.db import db_query
from .util import read_json

MAX_RULE_ROWS = 50


def load_rules():
    path = settings.data_dir / "patrol_rules.json"
    data = read_json(path, [])
    if not isinstance(data, list):
        return []
    rules = []
    for item in data:
        if not isinstance(item, dict):
            continue
        rule_id = str(item.get("id") or "").strip()
        sql = str(item.get("sql") or "").strip()
        if not rule_id or not sql:
            continue
        rules.append(item)
    return rules


def _load_overrides():
    path = settings.data_dir / "platform" / "rule_overrides.json"
    data = read_json(path, {})
    return data if isinstance(data, dict) else {}


def collect(state=None, force=False):
    """逐条执行对账规则；读取 platform/rule_overrides.json 中的启停、间隔、阈值与级别配置。"""
    rules = load_rules()
    overrides = _load_overrides()
    items = []
    notes = []
    ran = []
    complete_signatures = []
    skipped = []
    muted = []
    now = time.time()

    for rule in rules:
        rule_id = str(rule.get("id") or "").strip()
        signature = "rule:%s" % rule_id
        ov = overrides.get(rule_id) if isinstance(overrides.get(rule_id), dict) else {}
        if ov.get("enabled") is False or (state is not None and state.is_muted(signature)):
            muted.append(rule_id)
            continue

        try:
            interval = int(ov.get("window_min") or rule.get("interval_min") or settings.patrol_rule_interval_min or 240)
        except Exception:  # noqa: BLE001
            interval = settings.patrol_rule_interval_min
        interval = max(1, interval)
        if state is not None and not force:
            last = state.rule_last_run_ts(rule_id)
            if last and now - last < interval * 60:
                skipped.append(rule_id)
                continue

        result = db_query(rule.get("sql"), limit=MAX_RULE_ROWS, db=rule.get("db") or None)
        ran.append(rule_id)
        if state is not None:
            state.set_rule_last_run(rule_id, now)
        if not result.get("ok"):
            notes.append("规则 %s 执行失败：%s" % (rule_id, redact(result.get("error") or "未知错误")))
            continue

        rows = result.get("rows") or []
        if not any(result.get(field) for field in ("partial", "truncated", "truncation")):
            complete_signatures.append(signature)
        # 平台规则编辑器里的 threshold 是「不少于 N 条触发」，对应 patrol_rules.json 的「超过 threshold 行」（N - 1）
        if "threshold" in ov and ov.get("threshold") is not None:
            try:
                min_trigger = max(1, int(ov.get("threshold")))
            except Exception:  # noqa: BLE001
                min_trigger = 1
            threshold = min_trigger - 1
        else:
            threshold = rule.get("threshold")
            try:
                threshold = int(threshold or 0)
            except Exception:  # noqa: BLE001
                threshold = 0
        if len(rows) <= threshold:
            continue

        try:
            row_count = int(result.get("count") or len(rows))
        except Exception:  # noqa: BLE001
            row_count = len(rows)
        row_count = max(row_count, len(rows))
        shown_rows = redact_obj(rows[:5])
        sample = ""
        if rows:
            sample = redact(json.dumps(rows[0], ensure_ascii=False))[:300]
        raw_sev = ov.get("severity") or rule.get("severity") or "一般"
        if raw_sev == "警告":
            rule_sev = "一般"
        elif raw_sev == "提示":
            rule_sev = "一般"
        else:
            rule_sev = raw_sev
        item = {
            "kind": "rule",
            "signature": signature,
            "rule_id": rule_id,
            "title": str(ov.get("name") or rule.get("name") or rule_id),
            "service": str(ov.get("service") or rule.get("db") or ""),
            "domain": str(rule.get("domain") or ""),
            "count": row_count,
            "baseline": threshold,
            "rule_severity": rule_sev,
            "channel_id": str(ov.get("channel_id") or ""),
            "sample": sample,
            "rows": shown_rows,
            "description": str(ov.get("description") or rule.get("description") or ""),
            "action": rule.get("action"),
            "keywords": rule.get("keywords") or [],
            "source_records": rule.get("source_records") or [],
        }
        items.append(item)

    return {
        "ok": True,
        "items": items,
        "notes": notes,
        "rules_total": len(rules),
        "ran": ran,
        "complete_signatures": complete_signatures,
        "skipped": skipped,
        "muted": muted,
    }
