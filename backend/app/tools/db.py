"""数据库只读取证工具：直调智诊内置 skills/db-readonly 能力。"""

import json

from ..config import settings
from .skills import db_readonly


def _clip_rows(rows):
    clipped = []
    value_clipped = False
    for row in (rows or [])[:50]:
        item = {}
        for key, value in row.items():
            if isinstance(value, (int, float)) or value is None:
                item[key] = value
            else:
                value_clipped = value_clipped or len(str(value)) > 300
                item[key] = str(value)[:300]
        clipped.append(item)
    return clipped, value_clipped


def _bounded_list(items, limit=8000):
    values = list(items or [])
    selected = []
    for value in values:
        candidate = selected + [value]
        if len(json.dumps(candidate, ensure_ascii=False, default=str)) > limit:
            break
        selected = candidate
    return selected, len(selected) < len(values)


def db_query(sql, limit=100, db=None):
    try:
        data = db_readonly.db_query(
            sql=sql,
            db=db,
            limit=max(1, min(int(limit or 100), 200)),
            env=settings.db_env,
        )
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": str(exc)}

    if not data.get("ok"):
        return {"ok": False, "error": data.get("error") or "查询失败"}

    raw_rows = data.get("rows") or []
    rows, value_clipped = _clip_rows(raw_rows)
    data_clipped = bool(value_clipped or len(raw_rows) > len(rows))
    payload = {
        "ok": True,
        "env": data.get("env"),
        "database": data.get("database"),
        "count": data.get("count"),
        "limit_injected": data.get("limit_injected"),
        "rows_shown": len(rows),
        "rows_returned": len(raw_rows),
        "data_clipped": data_clipped,
        "rows": rows,
    }
    if data.get("note"):
        payload["note"] = data["note"]
    return payload


def db_tables(db=None):
    try:
        data = db_readonly.list_tables(db=db, env=settings.db_env)
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": str(exc)}
    if not data.get("ok"):
        return {"ok": False, "error": data.get("error") or "查询表清单失败"}
    raw_tables = data.get("tables") or []
    tables, data_clipped = _bounded_list(raw_tables)
    return {
        "ok": True,
        "env": data.get("env"),
        "database": data.get("database"),
        "count": data.get("count"),
        "tables": tables,
        "tables_shown": len(tables),
        "data_clipped": data_clipped,
    }


def db_desc(table, db=None):
    try:
        data = db_readonly.desc_table(table=table, db=db, env=settings.db_env)
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": str(exc)}
    if not data.get("ok"):
        return {"ok": False, "error": data.get("error") or "查询表结构失败"}
    raw_columns = data.get("rows") or []
    columns, data_clipped = _bounded_list(raw_columns)
    return {
        "ok": True,
        "env": data.get("env"),
        "database": data.get("database"),
        "columns": columns,
        "columns_shown": len(columns),
        "data_clipped": data_clipped,
    }
