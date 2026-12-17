"""定级规则常量，调整阈值只改这里。"""

import re

FUND_KEYWORDS = (
    "积分",
    "订单",
    "支付",
    "退款",
    "券",
    "发票",
    "point",
    "order",
    "pay",
    "payment",
    "refund",
    "coupon",
    "invoice",
)

SPIKE_FACTOR = 3.0
SPIKE_MIN_COUNT = 10
FUND_MIN_COUNT = 3
BASELINE_ROUNDS = 12

# 相同告警高频触发自动提升等级阈值
HIGH_FREQ_WINDOW_MIN = 60
HIGH_FREQ_WARN_1H_ROUNDS = 2
HIGH_FREQ_WARN_TOTAL_ROUNDS = 3
HIGH_FREQ_SEVERE_1H_ROUNDS = 4
HIGH_FREQ_SEVERE_1H_HITS = 50
HIGH_FREQ_SEVERE_TOTAL_ROUNDS = 6
HIGH_FREQ_CRITICAL_1H_ROUNDS = 4
HIGH_FREQ_CRITICAL_1H_HITS = 200
HIGH_FREQ_CRITICAL_TOTAL_ROUNDS = 10

LEVEL_ORDER = ("提示", "警告", "严重", "紧急")

# 已知客户端断开 / 框架自带日志噪声，不按严重处理。
CLIENT_NOISE_HINTS = (
    "getinputstream() has already been called",
    "broken pipe",
    "connection reset by peer",
)


def known_noise(text):
    value = (text or "").lower()
    for hint in CLIENT_NOISE_HINTS:
        if hint in value:
            return hint
    return ""


def _fund_hits(text):
    # 驼峰先拆词再小写，既让 uploadOrderInvoice 命中 order/invoice，又不让 NullPointer 命中 point。
    value = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", text or "").lower()
    hits = []
    for keyword in FUND_KEYWORDS:
        if keyword.isascii():
            pattern = r"(?<![a-z])%s(?![a-z])" % re.escape(keyword)
            if re.search(pattern, value):
                hits.append(keyword)
        elif keyword in value:
            hits.append(keyword)
    return hits


def fund_hits(text):
    return _fund_hits(text)


def _mean_count(baseline_counts):
    counts = [int(value or 0) for value in (baseline_counts or [])][-BASELINE_ROUNDS:]
    if not counts:
        return 0.0, 0
    return float(sum(counts)) / float(len(counts)), len(counts)


def is_spike(count, baseline_counts):
    return spike_info(count, baseline_counts)[0]


def spike_info(count, baseline_counts):
    mean, rounds = _mean_count(baseline_counts)
    count = int(count or 0)
    spike = bool(mean > 0 and count >= SPIKE_MIN_COUNT and count >= mean * SPIKE_FACTOR)
    return spike, mean, rounds


def evaluate(
    kind="log",
    count=0,
    baseline_counts=None,
    is_new=False,
    muted=False,
    mute_reason="",
    rule_severity=None,
    text="",
    new_min=3,
):
    """返回 (severity, reasons)。severity 取值：严重 / 一般 / 忽略。"""
    count = int(count or 0)
    if muted:
        reason = "签名已静默"
        if mute_reason:
            reason += "：%s" % mute_reason
        return "忽略", [reason]

    if kind == "rule":
        severity = rule_severity if rule_severity in ("严重", "一般", "忽略") else "一般"
        reasons = ["对账规则命中：返回 %d 行" % count]
        if severity == "忽略":
            reasons = ["对账规则配置为忽略"]
        return severity, reasons

    reasons = []
    if is_new and count >= new_min:
        reasons.append("历史未出现的新签名，本轮 %d 条（≥%d）" % (count, new_min))
        return "严重", reasons

    spike, mean, rounds = spike_info(count, baseline_counts)
    if spike:
        reasons.append(
            "突增 %.1f 倍（本轮 %d 条，近 %d 轮均值 %.1f 条）"
            % (float(count) / mean, count, rounds, mean)
        )
        return "严重", reasons

    hits = _fund_hits(text)
    if hits and count >= FUND_MIN_COUNT:
        reasons.append(
            "资金类关键词命中（%s）且本轮 %d 条（≥%d）" % ("、".join(hits[:5]), count, FUND_MIN_COUNT)
        )
        return "严重", reasons

    reasons.append("未命中严重规则：本轮 %d 条，历史均值 %.1f 条" % (count, mean))
    return "一般", reasons


def map_base_level(severity_value, kind="log", actionable=None, count=0):
    """把巡检内部定级（紧急/严重/一般/忽略）映射为平台显示级别（紧急/严重/警告/提示）。"""
    sev = str(severity_value or "")
    if sev == "紧急":
        return "紧急"
    if sev == "严重":
        return "严重"
    if sev == "忽略":
        return "提示"
    if kind == "rule" or actionable is True or int(count or 0) >= 10:
        return "警告"
    return "提示"


def evaluate_frequency_escalation(
    base_level,
    recent_1h_rounds=0,
    recent_1h_hits=0,
    total_hit_rounds=0,
    muted=False,
    is_noise=False,
    actionable=None,
    ai_category=None,
    is_baseline_steady=False,
):
    """根据相同告警高频触发统计判断是否升级等级。

    返回 dict:
      level: 生效显示等级（提示/警告/严重/紧急）
      patrol_severity: 巡检内部定级（忽略/一般/严重/紧急）
      base_level: 升级前基础等级
      escalated: bool
      reason: 升级原因说明（未升级为空串）
    """
    if muted:
        return {
            "level": "提示",
            "patrol_severity": "忽略",
            "base_level": "提示",
            "escalated": False,
            "reason": "",
        }

    base = base_level if base_level in LEVEL_ORDER else "提示"
    # 已知客户端断连噪声或 AI 明确判定为无需研发处理的告警，不做高频升级
    if is_noise or actionable is False:
        patrol_sev = "紧急" if base == "紧急" else ("严重" if base == "严重" else "一般")
        return {
            "level": base,
            "patrol_severity": patrol_sev,
            "base_level": base,
            "escalated": False,
            "reason": "",
        }

    r1h = max(0, int(recent_1h_rounds or 0))
    h1h = max(0, int(recent_1h_hits or 0))
    rtot = max(0, int(total_hit_rounds or 0))

    target = base
    reason = ""

    if base == "严重":
        if (
            r1h >= HIGH_FREQ_CRITICAL_1H_ROUNDS
            or h1h >= HIGH_FREQ_CRITICAL_1H_HITS
            or rtot >= HIGH_FREQ_CRITICAL_TOTAL_ROUNDS
        ):
            target = "紧急"
            reason = (
                "高频触发升级：近 1 小时触发 %d 轮（%d 条）、累计 %d 轮，由「严重」提升至「紧急」"
                % (r1h, h1h, rtot)
            )
    elif base == "警告":
        if not is_baseline_steady and (
            r1h >= HIGH_FREQ_SEVERE_1H_ROUNDS
            or h1h >= HIGH_FREQ_SEVERE_1H_HITS
            or rtot >= HIGH_FREQ_SEVERE_TOTAL_ROUNDS
        ):
            target = "严重"
            reason = (
                "高频触发升级：近 1 小时触发 %d 轮（%d 条）、累计 %d 轮，由「警告」提升至「严重」"
                % (r1h, h1h, rtot)
            )
    elif base == "提示":
        if not is_baseline_steady and (
            r1h >= HIGH_FREQ_SEVERE_1H_ROUNDS
            or h1h >= HIGH_FREQ_SEVERE_1H_HITS
            or rtot >= HIGH_FREQ_SEVERE_TOTAL_ROUNDS
        ):
            target = "严重"
            reason = (
                "高频触发升级：近 1 小时触发 %d 轮（%d 条）、累计 %d 轮，由「提示」提升至「严重」"
                % (r1h, h1h, rtot)
            )
        elif not is_baseline_steady and (
            r1h >= HIGH_FREQ_WARN_1H_ROUNDS or rtot >= HIGH_FREQ_WARN_TOTAL_ROUNDS
        ):
            target = "警告"
            reason = (
                "高频触发升级：近 1 小时触发 %d 轮、累计 %d 轮，由「提示」提升至「警告」"
                % (r1h, rtot)
            )

    escalated = LEVEL_ORDER.index(target) > LEVEL_ORDER.index(base)
    patrol_sev = "紧急" if target == "紧急" else ("严重" if target == "严重" else "一般")
    return {
        "level": target,
        "patrol_severity": patrol_sev,
        "base_level": base,
        "escalated": escalated,
        "reason": reason,
    }


def escalation_policy_summary():
    return {
        "window_min": HIGH_FREQ_WINDOW_MIN,
        "warn_1h_rounds": HIGH_FREQ_WARN_1H_ROUNDS,
        "warn_total_rounds": HIGH_FREQ_WARN_TOTAL_ROUNDS,
        "severe_1h_rounds": HIGH_FREQ_SEVERE_1H_ROUNDS,
        "severe_1h_hits": HIGH_FREQ_SEVERE_1H_HITS,
        "severe_total_rounds": HIGH_FREQ_SEVERE_TOTAL_ROUNDS,
        "critical_1h_rounds": HIGH_FREQ_CRITICAL_1H_ROUNDS,
        "critical_1h_hits": HIGH_FREQ_CRITICAL_1H_HITS,
        "critical_total_rounds": HIGH_FREQ_CRITICAL_TOTAL_ROUNDS,
        "text": (
            "提示→警告（近 1h ≥%d 轮或累计 ≥%d 轮）；"
            "警告→严重（近 1h ≥%d 轮 / ≥%d 条或累计 ≥%d 轮）；"
            "严重→紧急（近 1h ≥%d 轮 / ≥%d 条或累计 ≥%d 轮）"
            % (
                HIGH_FREQ_WARN_1H_ROUNDS,
                HIGH_FREQ_WARN_TOTAL_ROUNDS,
                HIGH_FREQ_SEVERE_1H_ROUNDS,
                HIGH_FREQ_SEVERE_1H_HITS,
                HIGH_FREQ_SEVERE_TOTAL_ROUNDS,
                HIGH_FREQ_CRITICAL_1H_ROUNDS,
                HIGH_FREQ_CRITICAL_1H_HITS,
                HIGH_FREQ_CRITICAL_TOTAL_ROUNDS,
            )
        ),
    }
