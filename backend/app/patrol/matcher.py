import re
import time
from pathlib import Path

from ..config import settings
from ..redact import redact
from ..tools.search import search

RECORD_DIR = "排查"
_CACHE = {}
_CACHE_TTL = 300

# 只保留有区分度的词：通用框架名、异常大类、请求字段全部排除。
_STOPWORDS = {
    "error",
    "errors",
    "exception",
    "exceptions",
    "throwable",
    "ioexception",
    "runtimeexception",
    "servletexception",
    "clientabortexception",
    "asyncrequestnotusableexception",
    "failed",
    "failure",
    "timeout",
    "timed",
    "null",
    "unknown",
    "unknownerror",
    "with",
    "from",
    "this",
    "that",
    "have",
    "will",
    "when",
    "then",
    "than",
    "true",
    "false",
    "class",
    "java",
    "javax",
    "lang",
    "org",
    "com",
    "net",
    "code",
    "request",
    "requests",
    "response",
    "servlet",
    "servlets",
    "dispatcher",
    "dispatcherservlet",
    "httphandlerservlet",
    "handlerservlet",
    "http",
    "https",
    "get",
    "post",
    "put",
    "delete",
    "patch",
    "api",
    "uri",
    "url",
    "msg",
    "message",
    "status",
    "system",
    "service",
    "controller",
    "handler",
    "filter",
    "chain",
    "processing",
    "process",
    "default",
    "global",
    "user-agent",
    "remote",
    "ip",
    "user-id",
    "trace-id",
    "spring",
    "springframework",
    "reactor",
    "apache",
    "catalina",
    "tomcat",
    "nio",
    "exec",
    "pool",
    "thread",
    "main",
    "globalexceptionhandler",
    "globalapiexceptiontranslator",
    "noresourcefoundexception",
    "methodargumentnotvalidexception",
}

_GENERIC_CN = {
    "请求失败",
    "请求参数",
    "参数错误",
    "系统错误",
    "系统异常",
    "服务异常",
    "处理失败",
    "未知错误",
    "操作失败",
    "数据异常",
    "定时任务",
    "任务执行",
    "执行失败",
    "空指针异常",
    "运行异常",
}

_BUSINESS_CLASS_RE = re.compile(
    r"\b[A-Z][A-Za-z0-9_$]*(?:ServiceImpl|Service|Controller|Handler|Support|Manager|Task|Job"
    r"|Listener|Filter|Request|Response|Client|Processor|Factory|Provider|Util|Utils|Mapper"
    r"|Repository|Scheduler)\b"
)
_CAMEL_RE = re.compile(r"\b[A-Za-z][A-Za-z0-9_$]{7,}\b")
_PATH_RE = re.compile(r"/[A-Za-z0-9_\-{}.$%~:]{4,}")
_CN_RE = re.compile(r"[\u4e00-\u9fff]{4,20}")


def _record_title(path):
    try:
        lines = Path(path).read_text(encoding="utf-8", errors="ignore").splitlines()
    except Exception:  # noqa: BLE001
        lines = []
    for line in lines[:40]:
        text = line.strip()
        if text.startswith("#"):
            title = text.lstrip("#").strip()
            if title:
                return title
    name = Path(path).stem
    if name == "记录":
        name = Path(path).parent.name
    return re.sub(r"^\d{4}-\d{2}-\d{2}-", "", name)


def _record_status(path):
    try:
        lines = Path(path).read_text(encoding="utf-8", errors="ignore").splitlines()
    except Exception:  # noqa: BLE001
        return ""
    for line in lines[:40]:
        match = re.search(r"状态\s*[:：]\s*(处理中|等外部|已结案)", line)
        if match:
            return match.group(1)
    return ""


def _relative(path):
    try:
        rel = Path(path).resolve().relative_to(settings.records_dir.resolve())
        return "records/" + rel.as_posix()
    except Exception:  # noqa: BLE001
        return redact(str(path))


def _resolve_source_record(value):
    if not value:
        return None
    raw = str(value).strip().replace("\\", "/")
    for prefix in ("records/", "排查/"):
        if raw.startswith(prefix):
            raw = raw[len(prefix) :]
            break
    path = Path(raw)
    if not path.is_absolute():
        path = settings.records_dir / path
    if path.is_dir():
        path = path / "记录.md"
    if path.is_file() and path.suffix == ".md":
        return str(path)
    return None


def _is_generic(term, min_len=3):
    value = (term or "").strip().strip("._-")
    if len(value) < min_len:
        return True
    if value.lower() in _STOPWORDS:
        return True
    if value in _GENERIC_CN:
        return True
    return False


def _add(terms, term, weight, min_len=3):
    term = (term or "").strip().strip("._-")
    if _is_generic(term, min_len):
        return
    for index, (existing, old_weight) in enumerate(terms):
        if existing.lower() == term.lower():
            if weight > old_weight:
                terms[index] = (existing, weight)
            return
    terms.append((term, weight))


def _business_classes(text):
    found = []
    for match in _BUSINESS_CLASS_RE.finditer(text or ""):
        value = match.group(0)
        if value.lower() in _STOPWORDS:
            continue
        found.append(value)
    return found


def _camel_terms(text):
    found = []
    for match in _CAMEL_RE.finditer(text or ""):
        value = match.group(0)
        upper = len(re.findall(r"[A-Z]", value))
        if upper < 2:
            continue
        lower = value.lower()
        if lower in _STOPWORDS or lower in _GENERIC_CN:
            continue
        if lower.endswith("exception") or lower.endswith("error"):
            continue
        found.append(value)
    return found


def _paths(text):
    found = []
    for match in _PATH_RE.finditer(text or ""):
        value = match.group(0).rstrip(".,;:)]}")
        if value.count("/") < 2:
            continue
        found.append(value)
    return found


def _cn_terms(text):
    return [match.group(0) for match in _CN_RE.finditer(text or "")]


def _build_terms(info):
    terms = []

    for keyword in info.get("keywords") or []:
        _add(terms, keyword, 3, min_len=2)

    exception_class = info.get("exception_class") or ""
    if exception_class and not _is_generic(exception_class):
        _add(terms, exception_class, 2)
        stripped = re.sub(r"(Exception|Error|Throwable)$", "", exception_class)
        if len(stripped) >= 4:
            _add(terms, stripped, 2)
        if exception_class == "NullPointerException":
            _add(terms, "NPE", 2)
        elif exception_class == "OutOfMemoryError":
            _add(terms, "OOM", 2)

    for code in info.get("alert_codes") or []:
        _add(terms, code, 3)

    message = info.get("message") or info.get("sample") or ""
    for path in _paths(message):
        _add(terms, path, 3)
    for value in _business_classes(message):
        _add(terms, value, 3)
    for value in _business_classes(info.get("logger_class") or ""):
        _add(terms, value, 3)
    for value in _cn_terms(message):
        _add(terms, value, 3)
    for value in _camel_terms(message):
        _add(terms, value, 2)

    return terms[:10]


def _score_record(path, lines, terms):
    text = "\n".join(lines).lower()
    content_score = 0.0
    strong = False
    for term, weight in terms:
        if term.lower() in text:
            content_score += weight
            if weight >= 3:
                strong = True
    bonus = 0.0
    status = _record_status(path)
    if status in ("处理中", "等外部"):
        bonus += 2.0
    name = Path(path).name
    match = re.match(r"(\d{4})-(\d{2})-(\d{2})", name)
    if match:
        bonus += int(match.group(1)) * 0.0001 + int(match.group(2)) * 0.001 + int(match.group(3)) * 0.01
    return content_score, bonus, strong


def _hit_line(lines, terms):
    """取候选记录里第一行命中区分词的原文，供 AI 判断是否同一问题。"""
    for line in lines:
        lower = line.lower()
        for term, _weight in terms:
            if term.lower() in lower:
                return redact(line.strip())[:240]
    return ""


def candidates(info, limit=3):
    """只按有区分度的词检索排查记录，返回最多 limit 个候选（标题 + 命中行）。"""
    terms = _build_terms(info)
    if not terms:
        return []

    pattern = "|".join(re.escape(term) for term, _weight in terms)
    cached = _CACHE.get(pattern)
    if cached and time.time() - cached[0] < _CACHE_TTL:
        return list(cached[1])

    records_root = settings.records_dir.resolve()
    if not records_root.is_dir():
        return []
    paths = [str(records_root)]
    result = search(pattern, paths, glob="*.md", max_per_file=20, context=0, timeout=30)
    records = {}
    root_norm = str(records_root).replace("\\", "/")
    if result.get("ok") and result.get("matches"):
        for line in str(result.get("matches")).splitlines():
            match = re.match(r"^(.*?\.md):\d+:(.*)$", line)
            if not match:
                continue
            path = match.group(1)
            if root_norm not in path.replace("\\", "/"):
                continue
            records.setdefault(path, []).append(match.group(2))

    ranked = []
    for path, lines in records.items():
        content_score, bonus, strong = _score_record(path, lines, terms)
        if content_score < 3 or not strong:
            continue
        ranked.append((content_score + bonus, content_score, path, lines))
    ranked.sort(key=lambda item: (item[0], item[1]), reverse=True)

    found = []
    for _score, _content, path, lines in ranked[: max(1, int(limit or 3))]:
        found.append(
            {
                "path": redact(_relative(path)),
                "title": redact(_record_title(path)),
                "line": _hit_line(lines, terms),
                "score": round(_score, 2),
            }
        )
    _CACHE[pattern] = (time.time(), found)
    return list(found)


def find(info):
    """对账规则用：优先 source_records，其次最相关的排查记录。"""
    for source in info.get("source_records") or []:
        path = _resolve_source_record(source)
        if path:
            return {"path": redact(_relative(path)), "title": redact(_record_title(path))}

    found = candidates(info, limit=1)
    if not found:
        return None
    item = found[0]
    return {"path": item["path"], "title": item["title"]}
