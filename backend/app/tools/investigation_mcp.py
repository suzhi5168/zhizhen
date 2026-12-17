"""只向排查进程暴露案卷取证工具。标准输出用于 MCP 消息。"""

import asyncio
import json
import re
import subprocess
import sys
from contextlib import redirect_stdout
from pathlib import Path

from ..config import settings
from ..evidence import safe_observation, tool_payload
from .base import ToolBox, VERIFY_TOOL_SCHEMAS, normalize_args
from .skills import db_readonly

TOOLS = {item["function"]["name"]: item["function"] for item in VERIFY_TOOL_SCHEMAS}
SQL_TOOLS = {"db_query", "db_tables", "db_desc"}
MAX_CALLS = 60


def _ops(group, command, args, env):
    if group == "db" and env not in {"prod", "prod-user", "prod-goods"}:
        return {"ok": False, "error": "无法确定只读生产数据库环境"}
    process = subprocess.run(
        [str(settings.ops_bin), group, command, "--env", env, *args],
        capture_output=True, text=True, timeout=55,
    )
    data = json.loads(process.stdout)
    if process.returncode or data.get("error"):
        data["ok"] = False
    return data


def _query_logs(args):
    flags = ["--service=" + str(args.get("service") or "all"), "--limit",
             str(min(50, max(1, int(args.get("limit", 25)))))]
    for key, flag in (("level", "--level"), ("last", "--last"), ("start", "--from"),
                      ("end", "--to"), ("trace_id", "--trace-id"), ("thread", "--thread"),
                      ("host", "--host"), ("code", "--code"), ("uri", "--uri"),
                      ("offset", "--offset"), ("order", "--order"), ("class_name", "--class")):
        value = args.get(key)
        if value is not None:
            flags.append(flag + "=" + str(value))
    keywords = args.get("keyword") or []
    if isinstance(keywords, str):
        keywords = [keywords]
    flags.extend("--keyword=" + str(word) for word in keywords[:8])
    data = _ops("logs", "query", flags, settings.log_env)
    for row in data.get("rows") or []:
        match = re.search(r"roki_ai_aio_([a-z0-9]+)", str(row.get("_index") or ""), re.I)
        if match:
            row["service"] = match.group(1)
    return data


def _query_db(name, args):
    flags = []
    if args.get("db"):
        db = str(args["db"])
        if not re.fullmatch(r"[A-Za-z0-9_]+", db):
            raise ValueError("数据库名无效")
        flags += ["--db", db]
    if name == "db_query":
        sql = db_readonly.validate_readonly_sql(args.get("sql", ""))
        flags += ["--limit", str(min(100, max(1, int(args.get("limit", 30))))), sql]
        return _ops("db", "query", flags, settings.db_env)
    if name == "db_desc":
        table = str(args.get("table") or "")
        if not re.fullmatch(r"[A-Za-z0-9_]+", table):
            raise ValueError("表名无效")
        return _ops("db", "desc", [*flags, table], settings.db_env)
    return _ops("db", "tables", flags, settings.db_env)


async def _execute(name, args):
    if name == "query_logs":
        return await asyncio.to_thread(_query_logs, args)
    if name in SQL_TOOLS:
        return await asyncio.to_thread(_query_db, name, args)
    return await ToolBox().execute(name, args)


async def serve(audit_path):
    count = 0
    for line in sys.stdin:
        try:
            request = json.loads(line)
        except ValueError:
            print(json.dumps({"jsonrpc": "2.0", "id": None,
                              "error": {"code": -32700, "message": "Parse error"}}), flush=True)
            continue
        if "id" not in request:
            continue
        method = request.get("method")
        response = {"jsonrpc": "2.0", "id": request["id"]}
        if method == "initialize":
            result = {
                "protocolVersion": request["params"]["protocolVersion"],
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "zhizhen", "version": "1.0.0"},
            }
        elif method == "tools/list":
            result = {"tools": [
                {"name": name, "description": item["description"], "inputSchema": item["parameters"]}
                for name, item in TOOLS.items()
            ]}
        elif method == "tools/call":
            params = request.get("params") or {}
            name = params.get("name")
            if not isinstance(name, str) or name not in TOOLS or count >= MAX_CALLS:
                result = {"isError": True, "content": [{"type": "text", "text": "工具不可用或已达到案卷取证次数上限"}]}
            else:
                count += 1
                args = normalize_args(name, params.get("arguments"))
                try:
                    with redirect_stdout(sys.stderr):
                        data = await _execute(name, args)
                except (TypeError, ValueError, OSError, subprocess.SubprocessError) as exc:
                    data = {"ok": False, "error": safe_observation(str(exc))}
                evidence_id = "E%d" % count
                record = safe_observation({"id": evidence_id, "tool": name, "args": args, "result": data})
                with audit_path.open("a", encoding="utf-8") as audit:
                    audit.write(json.dumps(record, ensure_ascii=False, default=str) + "\n")
                preview = dict(data)
                if isinstance(data.get("rows"), list):
                    preview["rows"] = [
                        {key: safe_observation(value)[:2400] if isinstance(value, str) else value
                         for key, value in row.items()}
                        if isinstance(row, dict) else row for row in data["rows"]
                    ]
                    if preview["rows"] != data["rows"]:
                        preview["data_clipped"] = True
                result = {"isError": data.get("ok") is False,
                          "content": [{"type": "text", "text": evidence_id + "\n" + tool_payload(preview)}]}
        elif method == "ping":
            result = {}
        else:
            response["error"] = {"code": -32601, "message": "Method not found"}
            result = None
        if result is not None:
            response["result"] = result
        print(json.dumps(response, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    asyncio.run(serve(Path(sys.argv[1])))
