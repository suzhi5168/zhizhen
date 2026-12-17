"""归档库只读接口：告警列表、告警详情、库统计。"""

import logging
from typing import Optional

from fastapi import APIRouter, HTTPException, Query

from ..config import settings
from . import query

logger = logging.getLogger(__name__)

router = APIRouter()


def _empty_detail():
    return {
        "alert": None,
        "alert_daily": [],
        "samples": [],
        "count_note": query.COUNT_NOTE,
    }


def _parse_time(value, name, end_of_day=False):
    if value is None or not str(value).strip():
        return None
    parsed = query.time_param(value, end_of_day=end_of_day)
    if parsed is None:
        raise HTTPException(status_code=400, detail="%s 时间格式不正确，应为 ISO 时间" % name)
    return parsed


@router.get("/api/archive/alerts")
async def archive_alerts(
    from_: Optional[str] = Query(None, alias="from"),
    to: Optional[str] = None,
    service: Optional[str] = None,
    severity: Optional[str] = None,
    q: Optional[str] = None,
    limit: int = 50,
    offset: int = 0,
):
    limit = max(1, min(int(limit or 50), 500))
    offset = max(0, int(offset or 0))
    if settings.demo_mode:
        return query.empty_list(limit, offset)
    from_text = _parse_time(from_, "from")
    to_text = _parse_time(to, "to", end_of_day=True)
    try:
        return query.list_alerts(
            from_text=from_text,
            to_text=to_text,
            service=service or None,
            severity=severity or None,
            q=q or None,
            limit=limit,
            offset=offset,
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning("归档告警查询失败：%s", exc)
        raise HTTPException(status_code=500, detail="归档库读取失败")


@router.get("/api/archive/alerts/{signature}")
async def archive_alert_detail(signature: str):
    if settings.demo_mode:
        return _empty_detail()
    try:
        data = query.get_alert(signature)
    except Exception as exc:  # noqa: BLE001
        logger.warning("归档告警详情查询失败：%s", exc)
        raise HTTPException(status_code=500, detail="归档库读取失败")
    if not data:
        raise HTTPException(status_code=404, detail="归档告警不存在")
    return data


@router.get("/api/archive/stats")
async def archive_stats():
    if settings.demo_mode:
        return query.empty_stats()
    try:
        return query.stats()
    except Exception as exc:  # noqa: BLE001
        logger.warning("归档库统计失败：%s", exc)
        raise HTTPException(status_code=500, detail="归档库读取失败")
