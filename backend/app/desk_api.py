"""AIO 智诊对话式工作室统一路由入口。

按能力模块解耦分流：
- 模块 A（auto_patrol）：线上巡检、告警队列、Kibana 日志、GitLab 线上代码与服务故障根因排查
- 模块 B（online_qa）：老板电器小程序、ROKI 食神 H5、积分订单工单等线上业务问答核查
- 模块 C（companion）：大肥鱼好朋友日常闲聊、投喂、哄睡、待办叮嘱与值班手账
"""

import asyncio
import json
import re
import time
from contextlib import suppress
from typing import Any, Dict, Optional
from uuid import UUID

from fastapi import APIRouter
from fastapi.responses import StreamingResponse
from pydantic import BaseModel

from .config import settings
from .modules import auto_patrol, companion, online_qa
from .modules.registry import (
    MODULE_AUTO_PATROL,
    MODULE_COMPANION,
    MODULE_ONLINE_QA,
    has_module,
    resolve_enabled_modules,
)
from .patrol import runtime as patrol_runtime
from .runtime_log import record_metric

router = APIRouter(prefix="/api/desk", tags=["desk"])
_PASTED_LOG = re.compile(
    r"(?m)^\s*(?:at\s+[\w.$/]+\(|Caused by:\s*[\w.$]+)"
    r"|\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}:\d{2}[^\n]*\b(?:ERROR|FATAL)\b"
)
_INVESTIGATE_ALERT = re.compile(r"^(?:鱼鱼[，,：:\s]*)?(?:请|帮我|请帮我)?排查[^\n]{0,20}(?:日志|告警|报错)")


class DeskChatReq(BaseModel):
    text: str
    context: Dict[str, Any] = {}


def _resp(
    intent: str,
    reply: str,
    bubble: str,
    action: Optional[Dict[str, Any]] = None,
    context: Optional[Dict[str, Any]] = None,
    started: Optional[float] = None,
    module: str = MODULE_COMPANION,
) -> Dict[str, Any]:
    record_metric(
        "desk_chat",
        intent=intent,
        module=module,
        action_type=(action or {}).get("type") if isinstance(action, dict) else None,
        has_context=bool(context and (context.get("signature") or context.get("case_id"))),
        ok=True,
        duration_ms=round((time.monotonic() - started) * 1000.0, 1) if started else 0.0,
    )
    return {
        "ok": True,
        "module": module,
        "intent": intent,
        "reply": reply,
        "bubble": bubble,
        "action": action,
        "context": context or {},
        "source": "live",
    }


@router.post("/chat")
async def desk_chat(req: DeskChatReq):
    return await _desk_chat(req)


@router.post("/chat/turns/{turn_id}/stop")
async def stop_chat_turn(turn_id: UUID):
    await patrol_runtime.stop_chat_turn(turn_id)
    return {"ok": True}


@router.post("/chat/stream")
async def desk_chat_stream(req: DeskChatReq):
    async def events():
        queue = asyncio.Queue(maxsize=16)

        async def emit(text):
            await queue.put({"type": "reply", "text": text})

        async def run():
            try:
                await queue.put({"type": "done", "data": await _desk_chat(req, emit)})
            except Exception:
                await queue.put({"type": "error", "error": "智诊未能完成这次回复。"})

        task = asyncio.create_task(run())
        try:
            while True:
                event = await queue.get()
                yield json.dumps(event) + "\n"
                if event["type"] in ("done", "error"):
                    break
        finally:
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task

    return StreamingResponse(events(), media_type="application/x-ndjson",
                             headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})


async def _desk_chat(req, emit=None):
    started = time.monotonic()
    raw = (req.text or "").strip()
    ctx = dict(req.context or {})
    role = str(ctx.get("role") or "dev").strip().lower()
    enabled_modules = resolve_enabled_modules(role)
    can_patrol = has_module(enabled_modules, MODULE_AUTO_PATROL)
    can_qa = has_module(enabled_modules, MODULE_ONLINE_QA)

    if not raw:
        return _resp("empty", "说一句想查什么，或者随便聊两句。", "我在听。", context=ctx, started=started)

    cur_cid = str(ctx.get("case_id") or "").strip()
    cur_title = str(ctx.get("title") or "").strip()

    # 原始日志和明确要求排查的消息优先立案。
    if (can_patrol and not cur_cid and not settings.demo_mode
            and patrol_runtime.store is not None and patrol_runtime.orchestrator is not None
            and (_PASTED_LOG.search(raw) or _INVESTIGATE_ALERT.match(raw))):
        result = auto_patrol.start_patrol_case(raw, ctx)
        return _resp(result["intent"], result["reply"], result["bubble"], result.get("action"),
                     result.get("context", ctx), started=started, module=MODULE_AUTO_PATROL)

    # 0. 纯对话工作室控制（切换预览视角 / 显隐房间图标 / 静音状态）
    if any(k in raw for k in ("切换运营视角", "切运营视角", "看看运营视角", "运营模式")):
        return _resp(
            "switch_role",
            "已切换到运营业务视角（仅启用线上业务问答与陪伴模块，隐藏运维告警与源码能力）。",
            "切到运营视角了，现在专心回答小程序和食神业务问题。",
            {"type": "set_role", "role": "biz"},
            dict(ctx, role="biz"),
            started=started,
            module=MODULE_COMPANION,
        )

    if any(k in raw for k in ("切换研发视角", "切研发视角", "切回研发", "研发模式", "完整模式")):
        return _resp(
            "switch_role",
            "已切回研发完整视角（启用自动排查、线上业务问答与陪伴全部模块）。",
            "切回研发视角了，自动巡检和日志代码模块全部就位。",
            {"type": "set_role", "role": "dev"},
            dict(ctx, role="dev"),
            started=started,
            module=MODULE_COMPANION,
        )

    if any(k in raw for k in ("隐藏图标", "收起图标", "藏起图标", "纯净房间")):
        return _resp(
            "studio_props_hide",
            "已暂时隐藏房间里的 ROBAM 图标摆件，需要时说「显示图标」即可恢复。",
            "图标先收起来了，房间清爽点。",
            {"type": "toggle_props", "visible": False},
            ctx,
            started=started,
            module=MODULE_COMPANION,
        )

    if any(k in raw for k in ("显示图标", "打开图标", "展示图标", "摆出图标")):
        return _resp(
            "studio_props_show",
            "已重新展示工作室里的 ROBAM 拟物图标槽位。",
            "图标都摆回桌面和墙上了。",
            {"type": "toggle_props", "visible": True},
            ctx,
            started=started,
            module=MODULE_COMPANION,
        )

    if raw in ("静音", "关闭声音", "打开声音", "开启声音", "声音") or ("静音" in raw and len(raw) <= 8):
        return _resp(
            "mute",
            "当前声音方案暂未开放，仅通过聊天气泡交流。",
            "现在是纯气泡静音模式。",
            {"type": "toggle_mute"},
            ctx,
            started=started,
            module=MODULE_COMPANION,
        )

    # 1. 模块 A：线上自动排查专属指令（未启用 auto_patrol 时礼貌拒答，绝不泄露运维能力）
    if can_patrol:
        patrol_res = await auto_patrol.try_handle_patrol_command(raw, ctx)
        if patrol_res is not None:
            return _resp(
                patrol_res["intent"],
                patrol_res["reply"],
                patrol_res["bubble"],
                patrol_res.get("action"),
                patrol_res.get("context", ctx),
                started=started,
                module=MODULE_AUTO_PATROL,
            )
    elif auto_patrol.is_patrol_command_text(raw):
        return _resp(
            "module_restricted",
            "当前视角仅开放「线上业务问答」能力，不提供服务器巡检、原始日志与代码排查。",
            "这边只负责小程序和食神业务咨询，线上告警排查不对外开放。",
            None,
            ctx,
            started=started,
            module=MODULE_ONLINE_QA,
        )

    # 2. 帮助 / 你会什么（按启用模块动态说明）
    if any(k in raw for k in ("你会什么", "怎么用", "帮助", "支持范围", "支持哪些")):
        if can_patrol:
            reply_text = (
                "我是大肥鱼，具备「线上自动排查」和「线上业务问答」两套能力。"
                "直接说话就能看高优告警、查 Kibana 日志、查小程序或食神业务问题，也能陪你聊天、记待办和写手账。"
            )
            bubble_text = "查告警、翻日志、问小程序或食神业务，或者随便聊两句，直接说就行。"
        else:
            reply_text = "我是大肥鱼，专门帮你核查老板电器小程序与 ROKI 食神的线上业务问题，平时也能聊两句或记备忘。"
            bubble_text = "小程序和食神的业务问题直接发我查就行，平时也能聊两句。"
        return _resp(
            "help",
            reply_text,
            bubble_text,
            {"type": "show_help"},
            ctx,
            started=started,
            module=MODULE_COMPANION,
        )

    store = patrol_runtime.store
    orchestrator = patrol_runtime.orchestrator

    # 3. 若当前案卷处于 awaiting_user，优先作为补充线索继续跑完案卷
    if cur_cid and not settings.demo_mode and store is not None and orchestrator is not None:
        existing = store.get(cur_cid)
        if existing is not None and existing.status == "awaiting_user":
            existing.history.append({"role": "user", "content": raw})
            existing.status = "running"
            store.save(existing)
            existing.emit("resume", {"message": "收到补充信息，继续排查"})
            patrol_runtime.start_case(existing, ctx.get("room_turn_id"))
            mod = getattr(existing, "module", MODULE_AUTO_PATROL)
            return _resp(
                "case_resumed",
                "已补充信息并继续核查案卷 %s。" % existing.id,
                "收到你补充的线索，我坐回电脑前接着往下查。",
                {"type": "track_case", "module": mod, "case_id": existing.id, "title": cur_title or raw[:36], "scene": "coding"},
                ctx,
                started=started,
                module=mod,
            )

    # 4. 模块 C：生活陪伴分流（投喂 / 哄睡 / 算力 / 待办 / 手账 / 好朋友知情闲聊）
    companion_res = await companion.handle_companion_chat(raw, ctx, enabled_modules, emit=emit)
    if companion_res is not None:
        return _resp(
            companion_res["intent"],
            companion_res["reply"],
            companion_res["bubble"],
            companion_res.get("action"),
            ctx,
            started=started,
            module=MODULE_COMPANION,
        )

    # 5. 深入排查立案分流：严格区分「线上业务问答（online_qa）」与「线上自动排查（auto_patrol）」
    if settings.demo_mode:
        return _resp("demo_blocked", "演示模式只读，无法发起真实排查。", "演示模式下不能新开排查。", context=ctx, started=started)

    if store is None or orchestrator is None:
        return _resp(
            "llm_unavailable",
            "大模型尚未就绪（请检查 DEEPSEEK_API_KEY），暂时无法发起自动分析。",
            "大模型还没配好 API Key，暂时没法自动分析。",
            {"type": "show_help"},
            ctx,
            started=started,
        )

    prefer_qa = (not can_patrol) or (
        can_qa and online_qa.is_online_qa_question(raw) and not auto_patrol.is_auto_patrol_question(raw)
    )
    if prefer_qa and can_qa:
        audience = "biz" if not can_patrol else "dev"
        qa_res = online_qa.start_online_qa_case(raw, ctx, audience=audience)
        return _resp(
            qa_res["intent"],
            qa_res["reply"],
            qa_res["bubble"],
            qa_res.get("action"),
            qa_res.get("context", ctx),
            started=started,
            module=MODULE_ONLINE_QA,
        )

    if can_patrol:
        patrol_case_res = auto_patrol.start_patrol_case(raw, ctx)
        return _resp(
            patrol_case_res["intent"],
            patrol_case_res["reply"],
            patrol_case_res["bubble"],
            patrol_case_res.get("action"),
            patrol_case_res.get("context", ctx),
            started=started,
            module=MODULE_AUTO_PATROL,
        )

    return _resp(
        "module_restricted",
        "当前视角未启用该排查模块。",
        "这个能力当前视角暂未开放。",
        None,
        ctx,
        started=started,
    )
