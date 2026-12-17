import asyncio
import json
import logging
import time

from . import alert_lifecycle
from .agents import prompts
from .config import settings
from .evidence import request_seeds, safe_excerpt, tool_payload
from .llm import LLMError, parse_json
from .opencode_investigation import OpenCodeError, run_opencode
from .patrol.util import iso_to_ts, ts_to_iso
from .redact import redact, redact_obj
from .tools.base import VERIFY_TOOL_NAMES
from .tools.skills import ensure_repo_fresh

logger = logging.getLogger(__name__)
_shutting_down = False


def prepare_shutdown():
    global _shutting_down
    _shutting_down = True


class InvestigationBudget:
    """单条排查的协作式时间预算。已发出的单个请求可以正常返回。"""

    def __init__(self, seconds):
        self.seconds = max(0.0, float(seconds))
        self.started_at = time.monotonic()
        self.deadline = self.started_at + self.seconds
        self.notified = False

    def expired(self):
        return time.monotonic() >= self.deadline

    def elapsed_sec(self):
        return max(0.0, time.monotonic() - self.started_at)


class Orchestrator:
    """多 Agent 编排：分诊 → 并行取证 → 根因 → 验证 → 报告 → 记忆。"""

    def __init__(self, llm, toolbox):
        self.llm = llm
        self.toolbox = toolbox

    @staticmethod
    def _budget_seconds(case):
        if case.trigger_type in ("auto", "manual_deep") or case.source == "patrol":
            return settings.investigation_auto_budget_sec
        return settings.investigation_chat_budget_sec

    @staticmethod
    def _budget_expired(case, stage=""):
        budget = getattr(case, "_investigation_budget", None)
        if budget is None or not budget.expired():
            return False
        case.budget_exhausted = True
        if not budget.notified:
            budget.notified = True
            case.emit(
                "budget_exhausted",
                {
                    "stage": stage,
                    "budget_sec": round(budget.seconds, 1),
                    "elapsed_sec": round(budget.elapsed_sec(), 1),
                    "message": "整案预算已到，停止发起新查询，用已有证据收尾",
                },
            )
        return True

    async def _run_stage(self, case, stage, operation):
        if self._budget_expired(case, stage):
            return False
        try:
            await operation()
        except LLMError as exc:
            if not self._budget_expired(case, stage):
                raise
            case.emit("stage_interrupted", {"stage": stage, "message": safe_excerpt(str(exc), 200)})
            return False
        return not self._budget_expired(case, stage)

    async def run(self, case):
        final_status = "error"
        stop_reason = ""
        try:
            case.status = "running"
            case.diagnosis_status = ""
            budget_sec = self._budget_seconds(case)
            case._investigation_budget = InvestigationBudget(budget_sec)
            case.investigation_budget_sec = int(round(budget_sec))
            case.budget_exhausted = False
            try:
                alert_lifecycle.begin_run(case)
            except Exception as exc:  # noqa: BLE001
                logger.warning("记录排查轮次失败 %s：%s", case.id, exc)
            case.emit("budget_started", {"budget_sec": case.investigation_budget_sec})
            if settings.investigation_backend == "opencode" and case.module == "auto_patrol":
                case.investigation_backend = "opencode"
                case.investigation_evidence = []
                case.repair_context = ""
                case.notification_brief = ""
                case.conclusion = case.report = case.report_title = ""
                await run_opencode(case, budget_sec)
                case.status = "done"
                final_status = "done"
                case.emit("done", {"message": "排查报告已生成", "diagnosis_status": case.diagnosis_status})
                return
            await self._run_stage(case, "request_evidence", lambda: self._collect_request_evidence(case))
            await self._run_stage(case, "triage", lambda: self._triage(case))
            if case.status == "awaiting_user":
                final_status = "awaiting_user"
                stop_reason = "needs_user_input"
                return
            await self._run_stage(case, "evidence", lambda: self._evidence(case))
            await self._run_stage(case, "rca", lambda: self._rca(case))
            await self._run_stage(case, "verify", lambda: self._verify(case))
            if not self._root_confirmed(case) and not self._budget_expired(case, "followup"):
                try:
                    if await self._continue_investigation(case):
                        await self._run_stage(case, "rca", lambda: self._rca(case))
                        await self._run_stage(case, "verify", lambda: self._verify(case))
                except LLMError as exc:
                    case.emit("followup_failed", {"message": safe_excerpt(exc, 200)})
            case.diagnosis_status = "confirmed" if self._root_confirmed(case) else "insufficient_evidence"
            self._budget_expired(case, "report")
            await self._report(case)
            if not self._budget_expired(case, "memory"):
                await self._memory(case)
            case.status = "done"
            final_status = "done"
            case.emit(
                "done",
                {
                    "message": "排查报告已生成",
                    "diagnosis_status": case.diagnosis_status,
                    "budget_exhausted": bool(case.budget_exhausted),
                },
            )
        except asyncio.CancelledError:
            if _shutting_down:
                case.status = "error"
                final_status = "error"
                stop_reason = "service_restart"
            else:
                case.status = "cancelled"
                final_status = "cancelled"
                stop_reason = "user_cancelled"
            raise
        except (LLMError, OpenCodeError) as exc:
            case.status = "error"
            case.conclusion = safe_excerpt(exc, 300)
            final_status = "error"
            stop_reason = case.conclusion
            case.emit("error", {"message": case.conclusion})
        except Exception as exc:  # noqa: BLE001
            case.status = "error"
            final_status = "error"
            stop_reason = safe_excerpt(str(exc), 300)
            case.emit("error", {"message": "排查过程异常: %s" % exc})
            case.emit("done", {"message": "排查终止"})
        finally:
            try:
                alert_lifecycle.finish_run(case, final_status, stop_reason)
            except Exception as exc:  # noqa: BLE001
                logger.warning("结束排查轮次失败 %s：%s", case.id, exc)

    async def _triage(self, case):
        case.emit("stage", {"stage": "triage", "status": "started", "title": "分诊"})
        data = await self.llm.json_chat(prompts.TRIAGE_SYSTEM, prompts.build_triage_input(case))
        valid_agents = ("logs", "db", "code", "knowledge")
        tasks = []
        for item in data.get("tasks") or []:
            if isinstance(item, dict) and item.get("agent") in valid_agents:
                tasks.append(item)
        tasks = tasks[: settings.max_evidence_agents]
        if not tasks:
            tasks = [
                {
                    "agent": "logs",
                    "focus": "先查最近 1 小时相关服务的 ERROR 日志，定位报错入口",
                    "hint": case.question[:40],
                }
            ]
        plan = {
            "domain": data.get("domain") or "其他",
            "summary": data.get("summary") or case.question,
            "clues": data.get("clues") or {},
            "tasks": tasks,
            "assumptions": data.get("assumptions") or [],
            "questions": data.get("questions") or [],
        }
        need_input = bool(data.get("need_user_input")) and bool(plan["questions"])
        if case.trigger_type in ("auto", "manual_deep") or case.request_evidence:
            primary = {
                "logs": "按请求证据定位上游响应和异常起点。结果不完整时缩窗或翻页",
                "code": "跟踪堆栈到上线分支的文件、行号和发起下游调用的代码",
                "knowledge": "检索 robam 历史事件、业务表和接口约定，核对是否同一机制",
                "db": "按代码和日志确定库表，用窄范围只读查询核对异常数据",
            }
            by_agent = {task["agent"]: task for task in reversed(tasks)}
            for name, focus in primary.items():
                by_agent.setdefault(name, {"agent": name, "focus": focus, "hint": ""})
            # 先保留日志与代码，再使用余下的取证任务。
            order = list(dict.fromkeys(["logs", "code", *by_agent.keys()]))
            plan["tasks"] = [by_agent[name] for name in order if name in by_agent][:settings.max_evidence_agents]
            need_input = False
        case.plan = plan
        case.emit("plan", {"plan": redact_obj(plan)})
        if need_input and not case.history:
            case.status = "awaiting_user"
            case.emit("question", {"questions": plan["questions"]})
            case.emit("stage", {"stage": "triage", "status": "paused", "title": "分诊"})
            return
        case.emit("stage", {"stage": "triage", "status": "done", "title": "分诊"})

    async def _collect_request_evidence(self, case):
        case.request_evidence = []
        seeds = request_seeds(case)
        seen = set()
        for sample in seeds[:2]:
            if self._budget_expired(case, "request_evidence"):
                break
            trace_id = sample.get("trace_id")
            observed_at = iso_to_ts(sample.get("time"))
            service = sample.get("service")
            thread = sample.get("thread")
            if trace_id:
                anchor = ("trace", trace_id)
                args = {"service": "all", "trace_id": trace_id, "limit": 25}
            elif observed_at and service and thread:
                anchor = ("thread", service, thread, observed_at)
                args = {"service": service, "thread": thread, "limit": 25, "order": "asc"}
                if sample.get("host"):
                    args["host"] = sample["host"]
            elif observed_at and service:
                anchor = ("sample", service, observed_at)
                args = {"service": service, "limit": 25, "order": "asc"}
            else:
                continue
            if anchor in seen:
                continue
            seen.add(anchor)
            if observed_at:
                radius = 120 if trace_id else (10 if thread else 15)
                args.update(start=ts_to_iso(observed_at - radius), end=ts_to_iso(observed_at + radius))
            else:
                args["last"] = "4h"
            rows = await self._collect_log_anchor(
                case,
                args,
                "同一 TraceId" if trace_id else (
                    "同服务和线程的候选日志，不能认定是同一请求" if thread
                    else "同服务和时间窗的候选日志，不能认定是同一请求"
                ),
            )
            if trace_id:
                continue
            if self._budget_expired(case, "request_evidence"):
                break
            discovered = list(dict.fromkeys(str(row.get("trace_id") or "") for row in rows))
            for found_trace in [value for value in discovered if value][:2]:
                if self._budget_expired(case, "request_evidence"):
                    break
                trace_anchor = ("trace", found_trace)
                if trace_anchor in seen:
                    continue
                seen.add(trace_anchor)
                trace_args = {"service": "all", "trace_id": found_trace, "limit": 25}
                if observed_at:
                    trace_args.update(start=ts_to_iso(observed_at - 120), end=ts_to_iso(observed_at + 120))
                else:
                    trace_args["last"] = "4h"
                await self._collect_log_anchor(
                    case, trace_args, "由候选日志发现的 TraceId，同一请求"
                )

    @staticmethod
    def _choose_context_rows(rows):
        if len(rows) <= 10:
            return rows
        selected = set(range(2)) | set(range(len(rows) - 2, len(rows)))
        errors = [
            index for index, row in enumerate(rows)
            if str(row.get("level") or "").upper() in ("ERROR", "FATAL")
        ]
        warnings = [
            index for index, row in enumerate(rows)
            if str(row.get("level") or "").upper() == "WARN"
        ]
        for index in errors + warnings:
            if len(selected) >= 10:
                break
            selected.add(index)
        return [rows[index] for index in sorted(selected)]

    @staticmethod
    def _merge_log_pages(pages):
        pages = [page for page in pages if isinstance(page, dict)]
        if not pages:
            return {"ok": False, "error": "日志查询没有返回结果", "rows": []}
        rows = []
        for page in pages:
            rows.extend(page.get("rows") or [])
        usable = [page for page in pages if page.get("ok") or page.get("rows")]
        last = usable[-1] if usable else pages[-1]
        partial = any(bool(page.get("partial")) for page in pages)
        errors = list(dict.fromkeys(
            str(page.get("error")) for page in pages if page.get("error")
        ))
        first = pages[0]
        return {
            "ok": not partial and not errors and all(bool(page.get("ok")) for page in pages),
            "error": "；".join(errors) or None,
            "env": first.get("env"),
            "from": first.get("from"),
            "to": first.get("to"),
            "total": first.get("total"),
            "total_relation": first.get("total_relation"),
            "count": len(rows),
            "rows_shown": len(rows),
            "next_offset": last.get("next_offset"),
            "truncated": bool(partial or last.get("next_offset") is not None or last.get("truncated")),
            "partial": partial,
            "data_clipped": any(bool(page.get("data_clipped")) for page in pages),
            "rows": rows,
        }

    async def _collect_log_anchor(self, case, args, precision):
        first = await self._request_log_page(case, args)
        if first.get("budget_exceeded"):
            return []
        pages = [first]
        next_offset = first.get("next_offset")
        if next_offset is not None:
            second = await self._request_log_page(case, {**args, "offset": next_offset})
            if not second.get("budget_exceeded"):
                pages.append(second)
        result = self._merge_log_pages(pages)
        rows = list(result.get("rows") or [])
        trace_ids = list(dict.fromkeys(str(row.get("trace_id") or "") for row in rows))
        trace_ids = [value for value in trace_ids if value][:8]
        case.request_evidence.append({
            "filter": args,
            "precision": precision,
            "ok": bool(result.get("ok")),
            "partial": bool(result.get("partial")),
            "truncated": bool(result.get("truncated")),
            "data_clipped": bool(result.get("data_clipped")),
            "next_offset": result.get("next_offset"),
            "total": result.get("total"),
            "fetched": len(rows),
            "context_sampled": len(rows) > 10,
            "trace_ids": trace_ids,
            "summary": prompts.summarize_tool_result(result),
            "rows": [{
                "time": row.get("time"),
                "service": row.get("service") or row.get("index"),
                "level": row.get("level"),
                "trace_id": row.get("trace_id"),
                "thread": row.get("thread"),
                "class": row.get("class"),
                "message": safe_excerpt(row.get("message"), 600),
                "stack": safe_excerpt(row.get("stack_trace"), 800),
            } for row in self._choose_context_rows(rows)],
        })
        return rows

    async def _request_log_page(self, case, args):
        if self._budget_expired(case, "request_evidence"):
            return {
                "ok": False,
                "error": "整案预算已到，未发起新的日志查询",
                "budget_exceeded": True,
                "rows": [],
            }
        case.emit("tool_call", {"agent": "logs", "tool": "query_logs", "args": args})
        result = await self.toolbox.execute("query_logs", args)
        case.emit("tool_result", {
            "agent": "logs", "tool": "query_logs", "ok": bool(result.get("ok")),
            "summary": prompts.summarize_tool_result(result),
        })
        return result

    async def _evidence(self, case, tasks=None):
        case.emit("stage", {"stage": "evidence", "status": "started", "title": "并行取证"})
        if self._budget_expired(case, "evidence"):
            case.emit("stage", {"stage": "evidence", "status": "done", "title": "并行取证"})
            return
        append = tasks is not None
        tasks = tasks if append else (case.plan or {}).get("tasks") or []
        if settings.patrol_auto_sync_repos and any(t.get("agent") == "code" for t in tasks):
            clue_svc = str(((case.plan or {}).get("clues") or {}).get("service") or "").strip()
            for svc in [s.strip() for s in clue_svc.split(",") if s.strip()][:2]:
                if self._budget_expired(case, "evidence"):
                    case.emit("stage", {"stage": "evidence", "status": "done", "title": "并行取证"})
                    return
                await asyncio.to_thread(ensure_repo_fresh, svc, 300)
                if self._budget_expired(case, "evidence"):
                    case.emit("stage", {"stage": "evidence", "status": "done", "title": "并行取证"})
                    return
        results = await asyncio.gather(
            *[self._evidence_agent(case, task) for task in tasks], return_exceptions=True
        )
        evidence = []
        for task, result in zip(tasks, results):
            if isinstance(result, Exception):
                result = {
                    "agent": task.get("agent"),
                    "summary": "取证失败: %s" % result,
                    "facts": [],
                    "gaps": [],
                }
            evidence.append(result)
        case.evidence = (case.evidence if append else []) + evidence
        for item in evidence:
            case.emit(
                "agent_done",
                {
                    "agent": item.get("agent"),
                    "summary": redact(item.get("summary") or ""),
                    "gaps": redact_obj(item.get("gaps") or []),
                },
            )
            for fact in item.get("facts") or []:
                case.emit(
                    "evidence",
                    {
                        "card": redact_obj(
                            {
                                "agent": item.get("agent"),
                                "title": fact.get("title") or "",
                                "detail": fact.get("detail") or "",
                                "source": fact.get("source") or "",
                            }
                        )
                    },
                )
        case.emit("stage", {"stage": "evidence", "status": "done", "title": "并行取证"})

    async def _evidence_agent(self, case, task):
        agent = task.get("agent") or "logs"
        focus = task.get("focus") or ""
        case.emit("agent_start", {"agent": agent, "focus": focus})
        schemas = self.toolbox.schemas_for(agent)
        if not schemas:
            return {"agent": agent, "summary": "无可用工具", "facts": [], "gaps": []}
        observations = []

        def partial_result():
            recent = observations[-12:]
            return {
                "agent": agent,
                "summary": "整案预算已到，保留已完成 %d 次工具调用，未形成本路最终结论" % len(observations),
                "facts": [
                    {
                        "title": "%s 查询结果" % item.get("tool"),
                        "detail": item.get("summary") or "",
                        "source": item.get("tool") or "",
                    }
                    for item in recent
                ],
                "gaps": ["整案预算已到，未完成本路根因结论"],
            }

        if self._budget_expired(case, "evidence"):
            return partial_result()
        system = prompts.EVIDENCE_SYSTEM.get(agent, prompts.EVIDENCE_SYSTEM["logs"])
        system = system.replace("ROUNDS", str(settings.max_tool_rounds))
        messages = [
            {"role": "system", "content": system},
            {"role": "user", "content": prompts.build_evidence_input(case, task)},
        ]
        content = ""
        for _ in range(settings.max_tool_rounds):
            if self._budget_expired(case, "evidence"):
                return partial_result()
            try:
                resp = await self.llm.tool_chat(messages, schemas)
            except LLMError:
                if self._budget_expired(case, "evidence"):
                    return partial_result()
                raise
            message = resp.choices[0].message
            tool_calls = message.tool_calls or []
            if not tool_calls:
                content = message.content or ""
                break
            messages.append(
                {
                    "role": "assistant",
                    "content": message.content or None,
                    "tool_calls": [
                        {
                            "id": call.id,
                            "type": "function",
                            "function": {
                                "name": call.function.name,
                                "arguments": call.function.arguments,
                            },
                        }
                        for call in tool_calls
                    ],
                }
            )
            for call in tool_calls:
                if self._budget_expired(case, "evidence"):
                    return partial_result()
                name = call.function.name
                try:
                    args = json.loads(call.function.arguments or "{}")
                except Exception:  # noqa: BLE001
                    args = {}
                case.emit("tool_call", {"agent": agent, "tool": name, "args": redact_obj(args)})
                if not self.toolbox.allows(agent, name):
                    result = {"ok": False, "error": "该取证 Agent 不允许使用工具 %s" % name}
                else:
                    result = await self.toolbox.execute(name, args)
                summary = prompts.summarize_tool_result(result)
                observations.append({"tool": name, "summary": redact(summary)[:500]})
                case.emit(
                    "tool_result",
                    {
                        "agent": agent,
                        "tool": name,
                        "ok": bool(result.get("ok")),
                        "summary": redact(summary),
                    },
                )
                messages.append(
                    {
                        "role": "tool",
                        "tool_call_id": call.id,
                        "content": tool_payload(result),
                    }
                )
        else:
            if self._budget_expired(case, "evidence"):
                return partial_result()
            messages.append(
                {
                    "role": "user",
                    "content": "工具调用预算已用完。请不要再调用工具，直接输出 JSON 取证结论。",
                }
            )
            try:
                resp = await self.llm.tool_chat(messages, schemas, tool_choice="none")
            except LLMError:
                if self._budget_expired(case, "evidence"):
                    return partial_result()
                raise
            content = resp.choices[0].message.content or ""
        try:
            data = parse_json(content) if content else {}
        except LLMError:
            data = {"summary": content[:300], "facts": [], "gaps": []}
        return {
            "agent": agent,
            "summary": data.get("summary") or "",
            "facts": data.get("facts") or [],
            "gaps": data.get("gaps") or [],
        }

    @staticmethod
    def _root_confirmed(case):
        if not case.hypotheses or not case.conclusion:
            return False
        confirmed_ids = {
            str(item.get("hypothesis_id")) for item in case.verdicts
            if isinstance(item, dict) and item.get("verdict") == "confirmed"
        }
        known_ids = {str(item.get("id")) for item in case.hypotheses if isinstance(item, dict)}
        return any(
            hypothesis_id in known_ids
            and any(
                str(check.get("hypothesis_id")) == hypothesis_id
                and check.get("ok")
                and not check.get("incomplete")
                for check in case.verification
                if isinstance(check, dict)
            )
            for hypothesis_id in confirmed_ids
        )

    async def _continue_investigation(self, case):
        if self._budget_expired(case, "followup"):
            return False
        case.emit("stage", {"stage": "evidence", "status": "started", "title": "按证据缺口补查"})
        plan = await self.llm.json_chat(prompts.FOLLOWUP_SYSTEM, prompts.build_followup_input(case), max_tokens=700)
        tasks = []
        for item in (plan.get("tasks") or [])[:2]:
            if isinstance(item, dict) and item.get("focus") and self.toolbox.schemas_for(item.get("agent")):
                tasks.append(item)
        if tasks and not self._budget_expired(case, "followup"):
            await self._evidence(case, tasks=tasks)
            return True
        case.emit("stage", {"stage": "evidence", "status": "done", "title": "缺口需要外部证据"})
        return False

    async def _rca(self, case):
        case.emit("stage", {"stage": "rca", "status": "started", "title": "根因分析"})
        data = await self.llm.json_chat(prompts.RCA_SYSTEM, prompts.build_rca_input(case))
        hypotheses = []
        for index, item in enumerate((data.get("hypotheses") or [])[:3]):
            if not isinstance(item, dict):
                continue
            confidence = item.get("confidence")
            if not isinstance(confidence, (int, float)):
                confidence = 0.5
            hypotheses.append(
                {
                    "id": item.get("id") or index + 1,
                    "statement": item.get("statement") or "",
                    "confidence": max(0.0, min(float(confidence), 1.0)),
                    "supporting": item.get("supporting") or [],
                    "gaps": item.get("gaps") or [],
                }
            )
        case.hypotheses = hypotheses
        case.emit("hypotheses", {"hypotheses": redact_obj(hypotheses)})
        case.emit("stage", {"stage": "rca", "status": "done", "title": "根因分析"})

    async def _run_checks(self, case, items):
        checks = []
        for item in items[:3]:
            if self._budget_expired(case, "verify"):
                break
            if not isinstance(item, dict):
                continue
            tool = item.get("tool")
            args = item.get("args") or {}
            if tool not in VERIFY_TOOL_NAMES or not isinstance(args, dict):
                continue
            case.emit("tool_call", {"agent": "verify", "tool": tool, "args": redact_obj(args)})
            result = await self.toolbox.execute(tool, args)
            summary = prompts.summarize_tool_result(result)
            case.emit(
                "tool_result",
                {"agent": "verify", "tool": tool, "ok": bool(result.get("ok")), "summary": redact(summary)},
            )
            checks.append(
                {
                    "hypothesis_id": item.get("hypothesis_id"),
                    "tool": tool,
                    "args": redact_obj(args),
                    "expectation": item.get("expectation") or "",
                    "ok": bool(result.get("ok")),
                    "incomplete": bool(result.get("partial") or result.get("data_clipped")),
                    "partial": bool(result.get("partial")),
                    "truncated": bool(result.get("truncated")),
                    "data_clipped": bool(result.get("data_clipped")),
                    "result": redact(summary),
                }
            )
        return checks

    async def _verify(self, case):
        case.verdicts = []
        case.conclusion = ""
        case.risk_assessment = None
        case.emit("stage", {"stage": "verify", "status": "started", "title": "假设验证"})
        if self._budget_expired(case, "verify"):
            case.emit("stage", {"stage": "verify", "status": "done", "title": "假设验证"})
            return
        plan = await self.llm.json_chat(
            prompts.VERIFY_PLAN_SYSTEM, prompts.build_verify_plan_input(case)
        )
        checks = await self._run_checks(case, (plan.get("checks") or [])[:3])
        failed = [check for check in checks if not check["ok"] or check["incomplete"]]
        if failed and not self._budget_expired(case, "verify"):
            try:
                fixed = await self.llm.json_chat(
                    prompts.VERIFY_FIX_SYSTEM,
                    "失败的检查：%s" % json.dumps(failed, ensure_ascii=False)[:4000],
                )
                checks += await self._run_checks(case, (fixed.get("checks") or [])[:3])
            except LLMError:
                pass
        case.verification = checks
        case.emit("verification", {"checks": redact_obj(checks)})
        if checks and not self._budget_expired(case, "verify"):
            conclude = await self.llm.json_chat(
                prompts.VERIFY_CONCLUDE_SYSTEM, prompts.build_verify_conclude_input(case, checks)
            )
            case.verdicts = conclude.get("verdicts") or []
            case.conclusion = conclude.get("conclusion") or ""
            raw_risk = conclude.get("risk_assessment")
            if isinstance(raw_risk, dict) and raw_risk.get("level"):
                case.risk_assessment = {
                    "level": str(raw_risk.get("level") or "待评估"),
                    "impact_scope": redact(str(raw_risk.get("impact_scope") or ""))[:300],
                    "basis": [redact(str(x))[:220] for x in (raw_risk.get("basis") or []) if x][:6],
                    "pending_confirmations": [
                        redact(str(x))[:220] for x in (raw_risk.get("pending_confirmations") or []) if x
                    ][:6],
                    "source": "structured",
                }
                case.emit("risk_assessment", {"risk_assessment": redact_obj(case.risk_assessment)})
            case.emit(
                "verdicts",
                {"verdicts": redact_obj(case.verdicts), "conclusion": redact(case.conclusion)},
            )
        case.emit("stage", {"stage": "verify", "status": "done", "title": "假设验证"})

    async def _report(self, case):
        case.emit("stage", {"stage": "report", "status": "started", "title": "生成报告"})
        report_prompt = (
            prompts.REPORT_BIZ_SYSTEM
            if getattr(case, "audience", "dev") == "biz"
            else prompts.REPORT_SYSTEM
        )
        data = await self.llm.json_chat(
            report_prompt, prompts.build_report_input(case), max_tokens=4000
        )
        case.report = data.get("markdown") or ""
        case.report_title = data.get("title") or ""
        case.emit("report", {"title": case.report_title, "markdown": redact(case.report)})
        case.emit("stage", {"stage": "report", "status": "done", "title": "生成报告"})

    async def _memory(self, case):
        if self._budget_expired(case, "memory"):
            return
        case.emit("stage", {"stage": "memory", "status": "started", "title": "知识沉淀"})
        data = await self.llm.json_chat(prompts.MEMORY_SYSTEM, prompts.build_memory_input(case))
        facts = []
        for item in (data.get("facts") or [])[:5]:
            if isinstance(item, dict) and item.get("fact"):
                facts.append({"fact": item.get("fact"), "target": item.get("target") or "知识/后端.md"})
            elif isinstance(item, str):
                facts.append({"fact": item, "target": "知识/后端.md"})
        case.knowledge = facts
        case.emit("knowledge", {"facts": redact_obj(facts)})
        case.emit("stage", {"stage": "memory", "status": "done", "title": "知识沉淀"})
