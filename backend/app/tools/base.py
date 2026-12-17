import asyncio
import time

from ..runtime_log import record_metric
from . import cases as cases_tool
from . import code as code_tool
from . import db as db_tool
from . import knowledge as knowledge_tool
from . import logs as logs_tool


def _fn(name, description, properties, required):
    return {
        "type": "function",
        "function": {
            "name": name,
            "description": description,
            "parameters": {
                "type": "object",
                "properties": properties,
                "required": required,
            },
        },
    }


LOG_SCHEMAS = [
    _fn(
        "query_logs",
        "查询线上 Kibana 日志（只读，通过智诊内置 log-query 能力）。keyword 是短语匹配，不是任意子串。单次时间窗最多 7 天。",
        {
            "service": {"type": "string", "description": "服务名：user/article/product/cookbook/ai/service/goods/gateway，多个用逗号分隔，或 all"},
            "level": {"type": "string", "description": "日志级别，如 ERROR / WARN / INFO，可空"},
            "keyword": {"type": "array", "items": {"type": "string"}, "description": "关键词列表，多个之间 AND，可空"},
            "last": {"type": "string", "description": "最近时间窗，如 15m / 2h / 4h15m / 1d；与 start/end 二选一"},
            "start": {"type": "string", "description": "起始时间，北京时间 YYYY-MM-DD HH:MM:SS"},
            "end": {"type": "string", "description": "结束时间，北京时间 YYYY-MM-DD HH:MM:SS"},
            "trace_id": {"type": "string", "description": "请求 TraceId 精确匹配。查请求链时用 all 并省略级别和关键词"},
            "thread": {"type": "string", "description": "线程名精确匹配。没有 TraceId 时配合服务和窄时间窗使用"},
            "host": {"type": "string", "description": "日志采集主机精确匹配，不能用于证明业务实例相同"},
            "code": {"type": "string", "description": "告警码精确匹配"},
            "uri": {"type": "string", "description": "请求路径精确匹配"},
            "offset": {"type": "integer", "description": "结果截断时，用 next_offset 和相同查询条件继续读取"},
            "order": {"type": "string", "enum": ["asc", "desc"], "description": "按时间排序，默认 asc"},
            "limit": {"type": "integer", "description": "返回条数，1-100，默认 30"},
        },
        ["service"],
    )
]

DB_SCHEMAS = [
    _fn(
        "db_query",
        "执行只读 SQL（智诊内置 db-readonly 能力，会话只读，自动补 LIMIT，最长 15 秒）。先查表结构再查数据。",
        {
            "sql": {"type": "string", "description": "单条只读 SQL，以 SELECT / SHOW / EXPLAIN / DESC / WITH 开头"},
            "limit": {"type": "integer", "description": "未写 LIMIT 时自动追加的条数，默认 100"},
            "db": {"type": "string", "description": "可选，指定库名（表名写成 库.表 时不需要）"},
        },
        ["sql"],
    ),
    _fn(
        "db_tables",
        "列出指定库或默认库的全部表名。",
        {
            "db": {"type": "string", "description": "可选，指定库名"},
        },
        [],
    ),
    _fn(
        "db_desc",
        "查看一张表的结构（列名、类型、注释）。",
        {
            "table": {"type": "string", "description": "表名"},
            "db": {"type": "string", "description": "可选，指定库名"},
        },
        ["table"],
    ),
]

CODE_SCHEMAS = [
    _fn(
        "search_code",
        "在智诊同步的线上分支代码镜像中做全文检索（只读，repo-sync）。先用它定位类名、接口路径、错误码、常量。",
        {
            "pattern": {"type": "string", "description": "检索词或正则"},
            "repo": {"type": "string", "description": "限定仓库：user/article/product/cookbook/ai/service/goods/gateway/parent/mini/web，可空表示全部已同步仓库"},
            "glob": {"type": "string", "description": "文件过滤，如 *.java / *.js / *.vue，可空"},
            "max_results": {"type": "integer", "description": "每个文件最多命中数，默认 5"},
        },
        ["pattern"],
    ),
    _fn(
        "read_file",
        "读取线上代码镜像内的文件内容（带行号、分支与 commit SHA，只读）。大文件请指定 start_line。",
        {
            "path": {"type": "string", "description": "相对线上代码镜像的路径，如 user/web/src/main/java/..."},
            "start_line": {"type": "integer", "description": "起始行号（从 1 开始），默认 1"},
            "max_lines": {"type": "integer", "description": "最多读取行数，默认 400"},
        },
        ["path"],
    ),
]

KNOWLEDGE_SCHEMAS = [
    _fn(
        "search_cases",
        "检索本系统的历史排查案例库，找相似问题的既往结论、证据与处置。",
        {
            "keyword": {"type": "string", "description": "检索词，用业务词或标识符"},
            "limit": {"type": "integer", "description": "返回案例数，默认 5"},
        },
        ["keyword"],
    ),
    _fn(
        "search_knowledge",
        "检索智诊和已接入的 robam 知识及排查记录，找相似案例、业务口径与踩坑。",
        {
            "keyword": {"type": "string", "description": "检索词，用业务词或标识符"},
            "max_results": {"type": "integer", "description": "每个文件最多命中数，默认 4"},
        },
        ["keyword"],
    ),
    _fn(
        "read_doc",
        "读取智诊知识库或排查归档文档（带行号，只读）。",
        {
            "path": {"type": "string", "description": "使用检索返回的路径，如 robam-knowledge/数据库.md"},
            "start_line": {"type": "integer", "description": "起始行号（从 1 开始），默认 1"},
            "max_lines": {"type": "integer", "description": "最多读取行数，默认 400"},
        },
        ["path"],
    ),
]

AGENT_TOOLS = {
    "logs": {"names": ["query_logs"], "schemas": LOG_SCHEMAS},
    "db": {"names": ["db_query", "db_tables", "db_desc"], "schemas": DB_SCHEMAS},
    "code": {"names": ["search_code", "read_file"], "schemas": CODE_SCHEMAS},
    "knowledge": {"names": ["search_cases", "search_knowledge", "read_doc"], "schemas": KNOWLEDGE_SCHEMAS},
}

VERIFY_TOOL_SCHEMAS = DB_SCHEMAS + LOG_SCHEMAS + CODE_SCHEMAS + KNOWLEDGE_SCHEMAS
VERIFY_TOOL_NAMES = {schema["function"]["name"] for schema in VERIFY_TOOL_SCHEMAS}

_DISPATCH = {
    "query_logs": lambda kwargs: logs_tool.query_logs(**kwargs),
    "db_query": lambda kwargs: db_tool.db_query(**kwargs),
    "db_tables": lambda kwargs: db_tool.db_tables(**kwargs),
    "db_desc": lambda kwargs: db_tool.db_desc(**kwargs),
    "search_code": lambda kwargs: code_tool.search_code(**kwargs),
    "read_file": lambda kwargs: code_tool.read_file(**kwargs),
    "search_knowledge": lambda kwargs: knowledge_tool.search_knowledge(**kwargs),
    "search_cases": lambda kwargs: cases_tool.search_cases(**kwargs),
    "read_doc": lambda kwargs: knowledge_tool.read_doc(**kwargs),
}


_ALIASES = {
    "query_logs": {
        "start_time": "start",
        "from": "start",
        "from_time": "start",
        "end_time": "end",
        "to": "end",
        "to_time": "end",
        "keywords": "keyword",
        "services": "service",
        "traceId": "trace_id",
        "trace-id": "trace_id",
        "path": "uri",
    },
    "db_query": {"query": "sql", "statement": "sql"},
    "db_desc": {"table_name": "table"},
    "search_code": {"query": "pattern", "keyword": "pattern", "q": "pattern"},
    "read_file": {"file_path": "path", "filepath": "path", "file": "path"},
    "read_doc": {"file_path": "path", "filepath": "path", "file": "path"},
    "search_knowledge": {"query": "keyword", "q": "keyword"},
    "search_cases": {"query": "keyword", "q": "keyword"},
}

_ALLOWED_ARGS = {
    "query_logs": {"service", "level", "keyword", "last", "start", "end", "limit",
                   "trace_id", "thread", "host", "code", "uri", "offset", "order"},
    "db_query": {"sql", "limit", "db"},
    "db_tables": {"db"},
    "db_desc": {"table", "db"},
    "search_code": {"pattern", "repo", "glob", "max_results"},
    "read_file": {"path", "start_line", "max_lines"},
    "read_doc": {"path", "start_line", "max_lines"},
    "search_knowledge": {"keyword", "max_results"},
    "search_cases": {"keyword", "limit"},
}


def normalize_args(name, args):
    if not isinstance(args, dict):
        return {}
    aliases = _ALIASES.get(name, {})
    allowed = _ALLOWED_ARGS.get(name)
    clean = {}
    for key, value in args.items():
        mapped = aliases.get(key, key)
        if allowed is not None and mapped not in allowed:
            continue
        clean[mapped] = value
    return clean


class ToolBox:
    def schemas_for(self, agent):
        return AGENT_TOOLS.get(agent, {}).get("schemas", [])

    def allows(self, agent, name):
        return name in AGENT_TOOLS.get(agent, {}).get("names", [])

    def verify_schemas(self):
        return VERIFY_TOOL_SCHEMAS

    async def execute(self, name, args):
        started = time.monotonic()
        fn = _DISPATCH.get(name)
        if fn is None:
            record_metric("tool_call", tool=name, ok=False, duration_ms=0.0, error="未知工具")
            return {"ok": False, "error": "未知或不可用工具: %s" % name}
        try:
            result = await asyncio.to_thread(fn, normalize_args(name, args or {}))
            duration_ms = round((time.monotonic() - started) * 1000.0, 1)
            ok = bool(isinstance(result, dict) and result.get("ok"))
            record_metric(
                "tool_call",
                tool=name,
                ok=ok,
                duration_ms=duration_ms,
                error=None if ok else (result.get("error") if isinstance(result, dict) else "返回异常"),
            )
            return result
        except TypeError as exc:
            duration_ms = round((time.monotonic() - started) * 1000.0, 1)
            record_metric("tool_call", tool=name, ok=False, duration_ms=duration_ms, error=str(exc))
            return {"ok": False, "error": "工具参数错误: %s" % exc}
        except Exception as exc:  # noqa: BLE001
            duration_ms = round((time.monotonic() - started) * 1000.0, 1)
            record_metric("tool_call", tool=name, ok=False, duration_ms=duration_ms, error=str(exc))
            return {"ok": False, "error": "工具执行异常: %s" % exc}
