"""模块 C：大肥鱼生活陪伴适配层（companion）。

将现有 pet_companion 的闲聊、互动、手账、待办封装为独立模块，并提供按启用模块过滤态势的能力，
确保后期运营/销售账号（未启用 auto_patrol）不会收到任何巡检轮次或服务端告警数据。
"""

from typing import Any, Dict, List, Optional

from ..pet_companion import (
    router as companion_router,
    start_companion_loop,
    stop_companion_loop,
    try_handle_companion_chat,
)
from .registry import MODULE_AUTO_PATROL, MODULE_COMPANION, has_module


def filter_situation_for_modules(situation: Dict[str, Any], enabled_modules: List[str]) -> Dict[str, Any]:
    """当未启用 auto_patrol 时，剥离全部巡检轮次、高优告警和故障详情。"""
    if has_module(enabled_modules, MODULE_AUTO_PATROL):
        return situation
    clean = dict(situation or {})
    clean["urgent_count"] = 0
    clean["today_runs"] = 0
    clean["alert_tension"] = "calm"
    clean["top_incident"] = None
    clean["minutes_to_next_patrol"] = 0
    return clean


async def handle_companion_chat(raw: str, ctx: Dict[str, Any], enabled_modules: List[str], emit=None) -> Optional[Dict[str, Any]]:
    """统一转调大肥鱼陪伴对话模块，并标注归属模块 ID。"""
    res = await try_handle_companion_chat(raw, ctx, emit=emit)
    if res is None:
        return None
    out = dict(res)
    out["module"] = MODULE_COMPANION
    return out


__all__ = [
    "companion_router",
    "start_companion_loop",
    "stop_companion_loop",
    "filter_situation_for_modules",
    "handle_companion_chat",
]
