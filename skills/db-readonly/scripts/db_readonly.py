#!/usr/bin/env python3
"""智诊内置 MySQL 生产只读查询能力（CLI + Python 模块双形态）。"""

import argparse
import json
import os
import re
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

_SKILLS_DIR = str(Path(__file__).resolve().parents[2])
if _SKILLS_DIR not in sys.path:
    sys.path.insert(0, _SKILLS_DIR)

from _common.config_loader import ConfigError, is_filled, load_datasources, load_secrets, mask_secrets

try:
    import pymysql
except ImportError:  # pragma: no cover
    pymysql = None  # type: ignore

DEFAULT_LIMIT = 100
MAX_LIMIT = 500
DEFAULT_MAX_EXEC_MS = 15000
DEFAULT_CONNECT_TIMEOUT = 10

READONLY_START = re.compile(r"^\s*(select|show|explain|desc|describe|with)\b", re.I)
FORBIDDEN = re.compile(
    r"\b(insert|update|delete|drop|alter|create|truncate|rename|replace|grant|revoke|"
    r"call|handler|load_file|outfile|dumpfile|lock|unlock|kill|shutdown)\b"
    r"|for\s+update|lock\s+in\s+share\s+mode|set\s+(global|session|persist|@@)"
    r"|\b(sleep|benchmark)\s*\(",
    re.I,
)
HAS_LIMIT = re.compile(r"\blimit\s+\d+", re.I)
SAFE_IDENT = re.compile(r"^[A-Za-z0-9_$]+$")
MISSING_TABLE_RE = re.compile(r"Table '([A-Za-z0-9_$]+)\.([A-Za-z0-9_$]+)' doesn't exist")
SYSTEM_DBS = {"information_schema", "performance_schema", "mysql", "sys"}


class DBError(RuntimeError):
    """数据库配置或查询异常。"""


class _Parser(argparse.ArgumentParser):
    def error(self, message):
        raise ValueError(message)


# ---------- SQL 只读校验 ----------


def strip_literals(sql: str) -> str:
    """剥离字符串字面量与 SQL 注释，避免误判正文中的关键词。"""
    s = re.sub(r"'(?:[^'\\]|\\.)*'", "''", sql)
    s = re.sub(r'"(?:[^"\\]|\\.)*"', '""', s)
    s = re.sub(r"--[^\n]*", "", s)
    s = re.sub(r"/\*.*?\*/", "", s, flags=re.S)
    return s


def validate_readonly_sql(sql: str) -> str:
    """校验 SQL 必须为单条安全只读语句，返回去掉尾部分号的 SQL。"""
    raw = str(sql or "").strip()
    if not raw:
        raise ValueError("SQL 不能为空")
    stripped = strip_literals(raw).strip().rstrip(";").strip()
    if not stripped:
        raise ValueError("SQL 为空")
    if ";" in stripped:
        raise ValueError("只允许执行单条只读 SQL 语句")
    if not READONLY_START.match(stripped):
        raise ValueError("只允许 SELECT / SHOW / EXPLAIN / DESC / WITH 开头的只读语句")
    hit = FORBIDDEN.search(stripped)
    if hit:
        raise ValueError("SQL 包含禁止的关键字或函数: %s" % hit.group(0))
    return raw.rstrip(";").strip()


# ---------- 配置与连接 ----------


def _load_db_section() -> Dict[str, Any]:
    ds = load_datasources()
    section = ds.get("database")
    if not isinstance(section, dict) or not isinstance(section.get("envs"), dict):
        raise DBError("datasources.yaml 缺少 database.envs 配置")
    return section


def _resolve_password(env_name: str, is_default: bool) -> str:
    env_key = "ZHIZHEN_DB_PASSWORD_" + re.sub(r"[^A-Za-z0-9]", "_", env_name).upper()
    pw = os.getenv(env_key, "").strip()
    if pw:
        return pw
    if is_default:
        pw = os.getenv("ZHIZHEN_DB_PASSWORD", "").strip()
        if pw:
            return pw
    secrets = load_secrets()
    db_sec = secrets.get("database") if isinstance(secrets.get("database"), dict) else {}
    entry = db_sec.get(env_name)
    if isinstance(entry, dict) and is_filled(entry.get("password")):
        return str(entry.get("password")).strip()
    if isinstance(entry, str) and is_filled(entry):
        return entry.strip()
    return ""


def _resolve_env(env: Optional[str] = None) -> Tuple[str, Dict[str, Any], str]:
    section = _load_db_section()
    envs = section.get("envs") or {}
    default_env = section.get("default")
    name = str(env or default_env or "").strip()
    if not name:
        raise DBError("未指定数据库环境，且 datasources.yaml 未设置 database.default")
    conf = envs.get(name)
    if not isinstance(conf, dict):
        raise ValueError("未知数据库环境: %s，可选: %s" % (name, ", ".join(envs) or "无"))
    password = _resolve_password(name, is_default=(name == str(default_env or "").strip()))
    return name, conf, password


def _validate_database_name(db_name: Optional[str], conf: Dict[str, Any]) -> str:
    target = str(db_name or conf.get("database") or "").strip()
    if not target:
        raise DBError("未指定数据库名")
    if not SAFE_IDENT.match(target):
        raise ValueError("非法库名: %s" % target)
    allowed = [str(x).strip() for x in (conf.get("allowed_databases") or []) if str(x).strip()]
    if allowed and target not in allowed:
        raise ValueError("库 %s 不在允许查询的白名单内（可选: %s）" % (target, ", ".join(allowed)))
    return target


def _connect(conf: Dict[str, Any], password: str, database: str):
    if pymysql is None:
        raise DBError("缺少 PyMySQL 依赖，请先执行 pip install PyMySQL")
    missing = [k for k in ("host", "user") if not is_filled(conf.get(k))]
    if missing:
        raise DBError("数据库缺少配置项: %s" % ", ".join(missing))
    if not is_filled(password):
        raise DBError("数据库只读密码未配置，请在 config/secrets.yaml 或 ZHIZHEN_DB_PASSWORD 填写")

    max_exec_ms = max(1000, min(int(conf.get("max_exec_ms") or DEFAULT_MAX_EXEC_MS), 60000))
    connect_timeout = max(2, min(int(conf.get("connect_timeout_sec") or DEFAULT_CONNECT_TIMEOUT), 30))
    conn = pymysql.connect(
        host=str(conf["host"]).strip(),
        port=int(conf.get("port") or 3306),
        user=str(conf["user"]).strip(),
        password=password,
        database=database,
        charset="utf8mb4",
        connect_timeout=connect_timeout,
        read_timeout=max_exec_ms // 1000 + 10,
        cursorclass=pymysql.cursors.DictCursor,
    )
    try:
        with conn.cursor() as cur:
            cur.execute("SET SESSION TRANSACTION READ ONLY")
            try:
                cur.execute("SET SESSION max_execution_time=%d" % max_exec_ms)
            except Exception:  # noqa: BLE001
                pass
    except Exception:
        conn.close()
        raise
    return conn


def _exec_single(conn, database: str, sql: str, limit: int) -> Dict[str, Any]:
    injected = False
    bare = strip_literals(sql)
    effective_sql = sql
    if (
        limit > 0
        and re.match(r"^\s*(select|with)\b", bare, re.I)
        and not HAS_LIMIT.search(bare)
    ):
        effective_sql = "%s LIMIT %d" % (sql, limit)
        injected = True
    with conn.cursor() as cur:
        cur.execute(effective_sql)
        rows = list(cur.fetchall()) if cur.description is not None else []
    return {
        "database": database,
        "sql": effective_sql,
        "limit_injected": injected,
        "count": len(rows),
        "rows": rows,
    }


def _locate_table(conn, table: str, prefix: str) -> Optional[str]:
    if not SAFE_IDENT.match(table):
        return None
    with conn.cursor() as cur:
        if prefix:
            cur.execute(
                "SELECT table_schema FROM information_schema.tables "
                "WHERE table_name = %s AND table_schema LIKE %s LIMIT 5",
                (table, prefix),
            )
        else:
            cur.execute(
                "SELECT table_schema FROM information_schema.tables "
                "WHERE table_name = %s AND table_schema NOT IN ('information_schema','performance_schema','mysql','sys') LIMIT 5",
                (table,),
            )
        rows = cur.fetchall() or []
    if not rows:
        return None
    first = rows[0] or {}
    return first.get("table_schema") or first.get("TABLE_SCHEMA")


# ---------- 公共 Python API ----------


def get_info(env: Optional[str] = None) -> Dict[str, Any]:
    section = _load_db_section()
    envs = section.get("envs") or {}
    default_env = str(section.get("default") or "").strip()
    if env is not None and env not in envs:
        raise ValueError("未知数据库环境: %s，可选: %s" % (env, ", ".join(envs)))
    items = []
    for name, conf in envs.items():
        if env is not None and name != env:
            continue
        conf = conf or {}
        pw = _resolve_password(name, is_default=(name == default_env))
        items.append(
            {
                "env": name,
                "desc": conf.get("desc") or "",
                "host": conf.get("host") or "",
                "port": int(conf.get("port") or 3306),
                "user": conf.get("user") or "",
                "database": conf.get("database") or "",
                "auto_locate_prefix": conf.get("auto_locate_prefix") or "",
                "allowed_databases": list(conf.get("allowed_databases") or []),
                "readonly_enforced": True,
                "password_configured": is_filled(pw),
                "driver_ready": pymysql is not None,
            }
        )
    return {"ok": True, "default": default_env, "envs": items}


def test_connection(env: Optional[str] = None, db: Optional[str] = None) -> Dict[str, Any]:
    started = time.monotonic()
    name, conf, password = _resolve_env(env)
    database = _validate_database_name(db, conf)
    try:
        conn = _connect(conf, password, database)
        try:
            with conn.cursor() as cur:
                cur.execute("SELECT 1 AS ok, DATABASE() AS current_db, @@transaction_read_only AS tx_ro")
                row = cur.fetchone() or {}
        finally:
            conn.close()
    except Exception as exc:  # noqa: BLE001
        return {
            "ok": False,
            "env": name,
            "host": conf.get("host") or "",
            "database": database,
            "latency_ms": max(1, int((time.monotonic() - started) * 1000)),
            "error": mask_secrets(str(exc), [password])[:300],
        }
    return {
        "ok": True,
        "env": name,
        "host": conf.get("host") or "",
        "database": row.get("current_db") or database,
        "transaction_read_only": bool(row.get("tx_ro")),
        "latency_ms": max(1, int((time.monotonic() - started) * 1000)),
    }


def list_databases(env: Optional[str] = None) -> Dict[str, Any]:
    name, conf, password = _resolve_env(env)
    database = _validate_database_name(None, conf)
    try:
        conn = _connect(conf, password, database)
        try:
            with conn.cursor() as cur:
                cur.execute("SHOW DATABASES")
                rows = cur.fetchall() or []
        finally:
            conn.close()
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "env": name, "error": mask_secrets(str(exc), [password])[:300]}

    dbs = []
    allowed = set(str(x).strip() for x in (conf.get("allowed_databases") or []) if str(x).strip())
    for row in rows:
        val = next(iter(row.values()), "") if isinstance(row, dict) else ""
        val = str(val).strip()
        if not val or val.lower() in SYSTEM_DBS:
            continue
        if allowed and val not in allowed:
            continue
        dbs.append(val)
    return {"ok": True, "env": name, "default_database": database, "databases": sorted(dbs)}


def db_query(sql: str, db: Optional[str] = None, limit: Optional[int] = None, env: Optional[str] = None) -> Dict[str, Any]:
    cleaned = validate_readonly_sql(sql)
    name, conf, password = _resolve_env(env)
    explicit_db = str(db).strip() if db else None
    database = _validate_database_name(explicit_db, conf)
    max_lim = max(1, min(int(conf.get("max_limit") or MAX_LIMIT), MAX_LIMIT))
    def_lim = max(1, min(int(conf.get("default_limit") or DEFAULT_LIMIT), max_lim))
    eff_limit = def_lim if limit is None else max(1, min(int(limit), max_lim))

    try:
        conn = _connect(conf, password, database)
        try:
            try:
                res = _exec_single(conn, database, cleaned, eff_limit)
                return {"ok": True, "env": name, **res}
            except pymysql.MySQLError as exc:
                err_text = str(exc)
                missing = MISSING_TABLE_RE.search(err_text)
                if missing and not explicit_db:
                    located = _locate_table(conn, missing.group(2), str(conf.get("auto_locate_prefix") or "").strip())
                    if located and located != database:
                        # 校验定位到的库满足白名单
                        located = _validate_database_name(located, conf)
                        conn.select_db(located)
                        res = _exec_single(conn, located, cleaned, eff_limit)
                        return {
                            "ok": True,
                            "env": name,
                            "note": "表 %s 不在默认库 %s，已自动改查 %s" % (missing.group(2), database, located),
                            **res,
                        }
                return {"ok": False, "env": name, "database": database, "error": mask_secrets("MySQL 错误: %s" % err_text, [password])[:400]}
        finally:
            conn.close()
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "env": name, "database": database, "error": mask_secrets(str(exc), [password])[:400]}


def list_tables(db: Optional[str] = None, env: Optional[str] = None) -> Dict[str, Any]:
    res = db_query("SHOW TABLES", db=db, limit=MAX_LIMIT, env=env)
    if not res.get("ok"):
        return res
    tables = [str(next(iter(row.values()), "")) for row in (res.get("rows") or []) if isinstance(row, dict)]
    return {
        "ok": True,
        "env": res.get("env"),
        "database": res.get("database"),
        "count": len(tables),
        "tables": tables,
    }


def desc_table(table: str, db: Optional[str] = None, env: Optional[str] = None) -> Dict[str, Any]:
    name = str(table or "").strip()
    if not name or not SAFE_IDENT.match(name):
        raise ValueError("非法表名: %s" % table)
    return db_query("SHOW FULL COLUMNS FROM `%s`" % name, db=db, limit=MAX_LIMIT, env=env)


# ---------- CLI ----------


def _emit(payload: Dict[str, Any], code: int = 0) -> int:
    print(json.dumps(payload, ensure_ascii=False, indent=2, default=str))
    return code


def _make_parser() -> _Parser:
    parser = _Parser(prog="db_readonly.py", description="智诊 MySQL 生产只读查询脚本")
    sub = parser.add_subparsers(dest="command", required=True, parser_class=_Parser)
    for cmd, desc in (
        ("info", "查看数据库配置（脱敏）"),
        ("test", "测试只读数据库连接"),
        ("databases", "列出可见业务库"),
        ("tables", "列出库内全部表名"),
        ("desc", "查看表结构"),
        ("query", "执行单条只读 SQL"),
    ):
        child = sub.add_parser(cmd, help=desc)
        child.add_argument("-e", "--env", default=None)
        if cmd in ("test", "tables", "desc", "query"):
            child.add_argument("-d", "--db", default=None, help="指定库名")
        if cmd == "desc":
            child.add_argument("table", help="表名")
        if cmd == "query":
            child.add_argument("sql", help="单条只读 SQL")
            child.add_argument("-l", "--limit", type=int, default=None, help="自动补 LIMIT 行数（1-500）")
    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    try:
        opts = _make_parser().parse_args(argv)
        if opts.command == "info":
            return _emit(get_info(opts.env))
        if opts.command == "test":
            payload = test_connection(env=opts.env, db=opts.db)
            return _emit(payload, 0 if payload.get("ok") else 1)
        if opts.command == "databases":
            payload = list_databases(env=opts.env)
            return _emit(payload, 0 if payload.get("ok") else 1)
        if opts.command == "tables":
            payload = list_tables(db=opts.db, env=opts.env)
            return _emit(payload, 0 if payload.get("ok") else 1)
        if opts.command == "desc":
            payload = desc_table(opts.table, db=opts.db, env=opts.env)
            return _emit(payload, 0 if payload.get("ok") else 1)
        if opts.command == "query":
            payload = db_query(opts.sql, db=opts.db, limit=opts.limit, env=opts.env)
            return _emit(payload, 0 if payload.get("ok") else 1)
        return _emit({"ok": False, "error": "未知命令"}, 2)
    except ValueError as exc:
        return _emit({"ok": False, "error": "参数或 SQL 校验失败: %s" % exc}, 2)
    except (DBError, ConfigError) as exc:
        return _emit({"ok": False, "error": str(exc)}, 1)
    except Exception as exc:  # noqa: BLE001
        return _emit({"ok": False, "error": "数据库查询异常 (%s)" % type(exc).__name__}, 1)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
