import hashlib
import re

_UUID_RE = re.compile(r"\b[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\b")
_PHONE_RE = re.compile(r"(?<!\d)1[3-9]\d{9}(?!\d)")
_IP_RE = re.compile(r"(?<!\d)(?:\d{1,3}\.){3}\d{1,3}(?!\d)")
_TIME_RE = re.compile(
    r"\d{4}[-/]\d{2}[-/]\d{2}[ T]\d{2}:\d{2}:\d{2}(?:[.,]\d{1,9})?"
    r"|\b\d{4}[-/]\d{2}[-/]\d{2}\b"
    r"|\b\d{2}:\d{2}:\d{2}(?:[.,]\d{1,9})?\b"
)
# 请求 ID 常以方括号出现，如 [4893c300]；网关日志里也出现过 4~5 位的短 ID。
_BRACKET_ID_RE = re.compile(r"\[[0-9a-fA-F]{4,}\]")
# 任意 6 位以上十六进制串（含纯数字，数字后续也会归一化）。
_HEX_RE = re.compile(r"\b0x[0-9a-fA-F]+\b|\b[0-9a-fA-F]{6,}\b")
_REQ_ID_RE = re.compile(r"\breq_[A-Za-z0-9_-]{4,}\b", re.IGNORECASE)
_TRACE_ID_RE = re.compile(
    r"(?i)\b(trace[-_]?id|traceid|span[-_]?id|spanid)\b\s*[:=]?\s*[A-Za-z0-9_-]{6,}"
)
# userId:123 / currentMemberId:RO... / withdrawalApplyId=... 这类业务 ID 也归一化。
_ENTITY_ID_RE = re.compile(
    r"(?i)\b([A-Za-z][A-Za-z0-9_-]*(?:id|ids|uid|openid|unionid))\s*[:=]\s*[A-Za-z0-9_-]{6,}"
)
# URL 查询串只保留参数名。
_QUERY_VALUE_RE = re.compile(r"([?&][A-Za-z0-9_.\[\]%-]+=)[^&\s\"'\]]+")
# 网关异常日志会拼接整个 User-Agent，保留字段名即可。
_USER_AGENT_RE = re.compile(r"(?i)\buser-agent\b\s+.*?(?=\s+msg\b|$)")
_QUOTED_RE = re.compile(r"\"[^\"]*\"|'[^']*'")
_FRAME_RE = re.compile(r"^\s*at\s+([\w.$<>]+)\(([^()]+)\)")
_DIGIT_RE = re.compile(r"\d+")
_SPACE_RE = re.compile(r"\s+")
_EXCEPTION_RE = re.compile(
    r"\b((?:[A-Za-z_$][\w$]*\.)*[A-Za-z_$][\w$]*(?:Exception|Error|Throwable))\b"
)
_HTTP_ERROR_RE = re.compile(r"Error \[([\w.$]+)\] for HTTP ([A-Z]+)")
_WRAPPER_RE = re.compile(
    r"^(?:Servlet\.service\(\)|\[[0-9a-fA-F]{4,}\]\s*Error\s*\["
    r"|GlobalExceptionHandler\b|GlobalApiExceptionTranslator\b"
    r"|Unexpected error occurred in scheduled task\b)"
)
_ALERT_A = "\x01PATROLA\x01"
_ALERT_B = "\x01PATROLB\x01"


def first_line(text, limit=200):
    for line in (text or "").splitlines():
        line = line.strip()
        if line:
            return line[:limit]
    return ""


def extract_exception_class(message, stack_trace="", logger_class=""):
    """优先从堆栈、其次从消息里找异常类名；都没有就用日志类名兜底。"""
    for text in (stack_trace, message):
        for line in (text or "").splitlines()[:10]:
            matches = list(_EXCEPTION_RE.finditer(line))
            if matches:
                return matches[-1].group(1).rsplit(".", 1)[-1]
    logger = (logger_class or "").split(":")[0].strip()
    if logger:
        return logger.rsplit(".", 1)[-1]
    return "UnknownError"


def root_cause_line(stack_trace):
    """取堆栈里第一行异常声明；一行内嵌多个异常时取最内层（最后一个）。"""
    for line in (stack_trace or "").splitlines()[:30]:
        text = line.strip()
        if not text or text.startswith("at ") or text.startswith("..."):
            continue
        matches = list(_EXCEPTION_RE.finditer(text))
        if not matches:
            continue
        match = matches[-1]
        tail = text[match.end():].strip()
        if tail:
            return match.group(1) + (tail if tail.startswith(":") else " " + tail)
        return match.group(1)
    return ""


def normalize_message(text):
    """归一化首行消息：去掉请求 ID、业务 ID、URL 参数值、数字串等易变内容。"""
    value = first_line(text, 500)
    if not value:
        return ""
    # 告警码先保护，避免被数字归一化吃掉。
    value = re.sub(r"\b110099\b", " %s " % _ALERT_A, value)
    value = re.sub(r"\b110098\b", " %s " % _ALERT_B, value)
    value = _UUID_RE.sub("<uuid>", value)
    value = _BRACKET_ID_RE.sub("<id>", value)
    value = _REQ_ID_RE.sub("<id>", value)
    value = _TRACE_ID_RE.sub(lambda m: m.group(1) + " <id>", value)
    value = _ENTITY_ID_RE.sub(lambda m: m.group(1) + "=<id>", value)
    value = _QUERY_VALUE_RE.sub(r"\1<value>", value)
    value = _USER_AGENT_RE.sub("user-agent <value>", value)
    value = _PHONE_RE.sub("<phone>", value)
    value = _IP_RE.sub("<ip>", value)
    value = _TIME_RE.sub("<time>", value)
    value = _HEX_RE.sub("<hex>", value)
    value = _QUOTED_RE.sub(
        lambda match: re.sub(r"[0-9a-fA-F]{6,}|\d+", "<value>", match.group(0)),
        value,
    )
    value = _DIGIT_RE.sub("<n>", value)
    value = value.replace(_ALERT_A, "110099").replace(_ALERT_B, "110098")
    value = _SPACE_RE.sub(" ", value).strip()
    return value[:300]


def is_wrapper_message(message):
    return bool(_WRAPPER_RE.search(first_line(message, 500)))


def signature_text(message, stack_trace=""):
    """签名主体：普通消息用归一化首行；通用包装消息用堆栈根因，避免同一错误拆成多个签名。"""
    first = first_line(message, 500)
    cause = root_cause_line(stack_trace)
    combined = cause or first
    if "NoResourceFoundException" in combined or "No static resource" in combined:
        # 404 扫描的路径千变万化，按服务归成一个签名，避免同类噪声拆成几十条。
        return "No static resource"
    if is_wrapper_message(first):
        if cause:
            return normalize_message(cause)
        match = _HTTP_ERROR_RE.search(first)
        if match:
            return "Error [%s] for HTTP" % match.group(1).rsplit(".", 1)[-1]
    return normalize_message(first)


def _stack_frame(stack_trace):
    for line in (stack_trace or "").splitlines():
        match = _FRAME_RE.match(line)
        if match:
            owner = match.group(1).replace("<", "").replace(">", "")
            return owner + "|" + re.sub(r"[0-9a-fA-F]{6,}|\d+", "<n>", match.group(2))
    return ""


def make_signature(service, exception_class, message, stack_trace=""):
    normalized = signature_text(message, stack_trace)
    raw = "%s|%s|%s|%s" % ((service or "unknown").lower(), (exception_class or "UnknownError"), normalized, _stack_frame(stack_trace))
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:12]


def alert_codes(text):
    found = []
    value = text or ""
    for code in ("110099", "110098"):
        if code in value:
            found.append(code)
    return found
