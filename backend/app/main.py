import asyncio
import json
import logging
import re
import time

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, RedirectResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from .archive.api import router as archive_router
from .archive import db as archive_db
from . import alert_lifecycle
from .config import settings
from .desk_api import router as desk_router
from .llm import LLM, LLMError
from .modules.online_qa import router as qa_router
from .modules.registry import router as modules_router
from .orchestrator import Orchestrator, prepare_shutdown
from .patrol import engine as patrol_engine
from .patrol import receipts as patrol_receipts
from .patrol import runtime as patrol_runtime
from .patrol.api import demo_case_detail, demo_case_summaries, router as patrol_router
from .patrol.scheduler import health as schedule_health, start_scheduler, stop_scheduler
from .pet_companion import (
    router as pet_companion_router,
    start_companion_loop,
    stop_companion_loop,
)
from .pet_demo import router as pet_router
from .platform_api import router as platform_router
from .runtime_log import log_access, setup_logging
from .store import CaseStore
from .tools.base import ToolBox

setup_logging()
logger = logging.getLogger(__name__)
app = FastAPI(title="AIO 智诊", version="0.1.0")

store = CaseStore()
toolbox = ToolBox()
llm = None
llm_error = ""
try:
    llm = LLM(
        settings.deepseek_api_key,
        settings.deepseek_base_url,
        settings.model_smart,
        settings.model_fast,
        request_timeout_sec=settings.llm_request_timeout_sec,
        max_retries=settings.llm_max_retries,
    )
except LLMError as exc:
    llm_error = str(exc)
orchestrator = Orchestrator(llm, toolbox) if llm is not None else None
patrol_runtime.configure(store, orchestrator, llm)
app.include_router(patrol_router)
app.include_router(archive_router)
app.include_router(platform_router)
app.include_router(desk_router)
app.include_router(modules_router)
app.include_router(qa_router)
app.include_router(pet_companion_router)
app.include_router(pet_router)


async def _on_startup():
    setup_logging()
    archive_db.initialize()
    patrol_receipts.interrupt_running()
    settings.knowledge_dir.mkdir(parents=True, exist_ok=True)
    settings.records_dir.mkdir(parents=True, exist_ok=True)
    recovered = store.recover_stale_running()
    patrol_engine.resume_auto_cases()
    logger.info(
        "智诊启动完成: patrol_enabled=%s, mode=%s, interval_min=%d, window=%s, recovered_cases=%d",
        settings.patrol_enabled,
        settings.patrol_schedule_mode,
        settings.patrol_interval_min,
        settings.patrol_log_window,
        len(recovered),
    )
    await start_scheduler()
    await start_companion_loop()


async def _on_shutdown():
    prepare_shutdown()
    patrol_receipts.interrupt_running()
    await stop_companion_loop()
    await stop_scheduler()


app.add_event_handler("startup", _on_startup)
app.add_event_handler("shutdown", _on_shutdown)


class StartReq(BaseModel):
    question: str


class ReplyReq(BaseModel):
    text: str


class ApproveReq(BaseModel):
    approved: bool


@app.get("/api/health")
async def health():
    schedule = schedule_health()
    return {
        "ok": True,
        "llm_ready": llm is not None,
        "llm_error": llm_error,
        "model": settings.model_smart,
        "llm_request_timeout_sec": settings.llm_request_timeout_sec,
        "llm_max_retries": settings.llm_max_retries,
        "investigation_auto_budget_sec": settings.investigation_auto_budget_sec,
        "investigation_chat_budget_sec": settings.investigation_chat_budget_sec,
        "investigation_backend": settings.investigation_backend,
        "investigation_model": settings.opencode_model if settings.investigation_backend == "opencode" else settings.model_smart,
        "db_env": settings.db_env,
        "log_env": settings.log_env,
        "patrol_schedule_mode": settings.patrol_schedule_mode,
        "patrol_interval_min": settings.patrol_interval_min,
        "patrol_log_window": settings.patrol_log_window,
        "scheduler_active": schedule["active"],
        "patrol_overdue": schedule["overdue"],
        "patrol_overdue_since": schedule["overdue_since"],
        "patrol_overdue_reason": schedule["overdue_reason"],
        "config_dir": str(settings.config_dir),
        "logs_dir": str(settings.logs_dir),
        "log_keep_days": settings.log_keep_days,
        "cases": len(store.cases),
    }


@app.get("/api/presets")
async def presets():
    path = settings.data_dir / "presets.json"
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return []


@app.get("/api/cases")
async def list_cases(module: str = ""):
    if settings.demo_mode:
        return demo_case_summaries()
    items = store.list_summaries()
    mod = (module or "").strip().lower()
    if mod:
        items = [item for item in items if (item.get("module") or "auto_patrol") == mod]
    return items


@app.post("/api/cases")
async def start_case(req: StartReq):
    if settings.demo_mode:
        raise HTTPException(status_code=503, detail="演示模式只读，不创建新案卷")
    question = (req.question or "").strip()
    if not question:
        raise HTTPException(status_code=400, detail="问题描述不能为空")
    if orchestrator is None:
        raise HTTPException(status_code=503, detail=llm_error or "大模型未配置")
    case = store.create(question)
    patrol_runtime.start_case(case)
    return {"id": case.id}


@app.get("/api/cases/{case_id}")
async def get_case(case_id: str):
    if settings.demo_mode:
        data = demo_case_detail(case_id)
        if not data:
            raise HTTPException(status_code=404, detail="案卷不存在")
        return data
    case = store.get(case_id)
    if not case:
        raise HTTPException(status_code=404, detail="案卷不存在")
    return case.snapshot()


@app.get("/api/cases/{case_id}/record")
async def get_case_record(case_id: str):
    """返回案卷的发生记录、排查轮次、诊断和版本化输出。"""
    record = alert_lifecycle.record_for_case(case_id)
    if not record:
        raise HTTPException(status_code=404, detail="案卷记录不存在")
    return record


@app.post("/api/cases/{case_id}/reply")
async def reply_case(case_id: str, req: ReplyReq):
    if settings.demo_mode:
        raise HTTPException(status_code=503, detail="演示模式只读，不继续排查")
    case = store.get(case_id)
    if not case:
        raise HTTPException(status_code=404, detail="案卷不存在")
    text = (req.text or "").strip()
    if not text:
        raise HTTPException(status_code=400, detail="补充信息不能为空")
    if case.status in ("running", "created"):
        raise HTTPException(status_code=409, detail="排查正在进行中")
    if case.status == "cancelled":
        raise HTTPException(status_code=409, detail="案卷已停止，请重新发起排查")
    if orchestrator is None:
        raise HTTPException(status_code=503, detail=llm_error or "大模型未配置")
    case.history.append({"role": "user", "content": text})
    case.status = "running"
    store.save(case)
    case.emit("resume", {"message": "收到补充信息，重新排查"})
    patrol_runtime.start_case(case)
    return {"ok": True}


@app.post("/api/cases/{case_id}/stop")
async def stop_case(case_id: str):
    case = store.get(case_id) if not settings.demo_mode else None
    if not case:
        raise HTTPException(status_code=404, detail="案卷不存在")
    if not await patrol_runtime.stop_case(case):
        raise HTTPException(status_code=409, detail="案卷当前没有可停止的排查")
    return {"ok": True}


@app.get("/api/cases/{case_id}/repair-context")
async def get_repair_context(case_id: str):
    case = store.get(case_id)
    if settings.demo_mode or not case or case.status != "done" or not case.repair_context:
        raise HTTPException(status_code=404, detail="这份案卷没有修复上下文")
    return {"markdown": case.repair_context}


def _slugify(text, limit=40):
    cleaned = re.sub(r"[\s/\\:*?\"<>|#%&{}$!'@+`=~^\[\]（）()]+", "-", text or "")
    cleaned = cleaned.strip("-·。.，,")
    if len(cleaned) > limit:
        cleaned = cleaned[:limit]
        if "-" in cleaned:
            trimmed = cleaned.rsplit("-", 1)[0]
            if len(trimmed) >= 12:
                cleaned = trimmed
    return cleaned or "线上问题"


def _append_line(path, line):
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists() and path.stat().st_size > 0:
        with path.open("rb") as reader:
            reader.seek(-1, 2)
            if reader.read(1) != b"\n":
                with path.open("a", encoding="utf-8") as handle:
                    handle.write("\n")
    with path.open("a", encoding="utf-8") as handle:
        handle.write(line + "\n")


@app.post("/api/cases/{case_id}/knowledge/approve")
async def approve_knowledge(case_id: str, req: ApproveReq):
    case = store.get(case_id)
    if not case:
        raise HTTPException(status_code=404, detail="案卷不存在")
    case.knowledge_approved = bool(req.approved)
    files = []
    if req.approved and case.knowledge:
        date = case.created_at[:10]
        knowledge_root = settings.knowledge_dir.resolve()
        knowledge_root.mkdir(parents=True, exist_ok=True)
        for item in case.knowledge:
            raw_target = str(item.get("target") or "后端.md").strip().replace("\\", "/")
            for prefix in ("知识/", "knowledge/"):
                if raw_target.startswith(prefix):
                    raw_target = raw_target[len(prefix) :]
                    break
            target_path = (knowledge_root / raw_target).resolve()
            if knowledge_root not in target_path.parents:
                target_path = knowledge_root / "后端.md"
            _append_line(target_path, "- %s（%s，来源：排查）" % ((item.get("fact") or "").strip(), date))
            if str(target_path) not in files:
                files.append(str(target_path))
        audit = settings.data_dir / "knowledge" / "inbox.md"
        audit.parent.mkdir(parents=True, exist_ok=True)
        with audit.open("a", encoding="utf-8") as handle:
            handle.write(
                "\n## %s %s（案例 %s）\n"
                % (case.created_at, case.report_title or case.question[:40], case.id)
            )
            for item in case.knowledge:
                handle.write(
                    "- %s（写入 %s）\n" % (item.get("fact"), item.get("target") or "knowledge/后端.md")
                )
    store.save(case)
    case.emit("knowledge_approved", {"approved": case.knowledge_approved, "files": files})
    return {"ok": True, "approved": case.knowledge_approved, "files": files}


@app.post("/api/cases/{case_id}/archive")
async def archive_case(case_id: str, req: ApproveReq):
    case = store.get(case_id)
    if not case:
        raise HTTPException(status_code=404, detail="案卷不存在")
    if not req.approved:
        return {"ok": True, "written": False}
    if not case.report:
        raise HTTPException(status_code=400, detail="报告还没生成")
    date = case.created_at[:10]
    title = case.report_title or case.question[:20]
    path = settings.records_dir / date[:7] / ("%s-%s.md" % (date, _slugify(title)))
    if path.exists():
        return {"ok": False, "exists": True, "path": str(path), "message": "同名排查记录已存在，未写入"}
    content = case.report.strip()
    if not content.startswith("#"):
        content = "# %s\n\n%s" % (title, content)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content + "\n", encoding="utf-8")
    case.archive_path = str(path)
    store.save(case)
    case.emit("archived", {"path": str(path)})
    return {"ok": True, "written": True, "path": str(path)}


def _sse(event):
    return "data: %s\n\n" % json.dumps(event, ensure_ascii=False)


@app.get("/api/cases/{case_id}/events")
async def case_events(case_id: str, after: int = 0):
    case = store.get(case_id)
    if not case:
        raise HTTPException(status_code=404, detail="案卷不存在")
    queue = case.subscribe()

    async def generator():
        last = after - 1
        try:
            for event in list(case.events):
                if event["seq"] >= after:
                    last = event["seq"]
                    yield _sse(event)
            while True:
                try:
                    event = await asyncio.wait_for(queue.get(), timeout=15)
                except asyncio.TimeoutError:
                    yield ": ping\n\n"
                    continue
                if event["seq"] <= last:
                    continue
                last = event["seq"]
                yield _sse(event)
        finally:
            case.unsubscribe(queue)

    return StreamingResponse(
        generator(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
            "Connection": "keep-alive",
        },
    )


app.mount("/static", StaticFiles(directory=str(settings.web_dir)), name="static")


@app.middleware("http")
async def no_cache_static(request, call_next):
    started = time.monotonic()
    path = request.url.path
    try:
        response = await call_next(request)
    except Exception:
        duration_ms = (time.monotonic() - started) * 1000.0
        client_ip = request.client.host if request.client else ""
        log_access(request.method, path, 500, duration_ms, client_ip)
        logger.exception("HTTP 请求未捕获异常: %s %s", request.method, path)
        raise
    if path.startswith("/static/"):
        response.headers["Cache-Control"] = "no-cache, must-revalidate"
    # 过滤正常静态素材访问，记录所有 API、页面与异常静态请求
    if not path.startswith("/static/") or response.status_code >= 400:
        duration_ms = (time.monotonic() - started) * 1000.0
        client_ip = request.client.host if request.client else ""
        log_access(request.method, path, response.status_code, duration_ms, client_ip)
    return response


@app.get("/")
async def index():
    return FileResponse(str(settings.web_dir / "pet.html"))


@app.get("/workbench", include_in_schema=False)
async def workbench_redirect():
    return RedirectResponse(url="/", status_code=302)
