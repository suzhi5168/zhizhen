"""AIO 智诊 /pet 本地试用：回放数据源、聊天指令与隔离配置。

本模块只服务 /pet 演示页，不改动 /api/platform 的真实配置。
返回结构刻意对齐现有 `/api/patrol/status`、`/api/platform/overview`、
`/api/platform/alerts/{signature}`、`/api/platform/logs`、`/api/platform/settings/general`，
后续切换到实况时只需要换 API base 与事件来源。
"""

from __future__ import annotations

import copy
import json
import re
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import FileResponse
from pydantic import BaseModel

from .config import settings

router = APIRouter()

PET_DIR = settings.data_dir / "pet_demo"
SCENARIO_PATH = PET_DIR / "scenario.json"
CONFIG_PATH = PET_DIR / "general_settings.json"

DEFAULT_CONFIG: Dict[str, Any] = {
    "env_label": "本地演示",
    "patrol_enabled": True,
    "patrol_interval_min": 10,
    "patrol_rule_interval_min": 60,
    "patrol_log_window": "30m",
    "source": "local_demo",
}

RESET_CONFIG = dict(DEFAULT_CONFIG)


class DemoGeneralSettingsPayload(BaseModel):
    env_label: Optional[str] = None
    patrol_enabled: Optional[bool] = None
    patrol_interval_min: Optional[int] = None
    patrol_rule_interval_min: Optional[int] = None
    patrol_log_window: Optional[str] = None


class PetChatReq(BaseModel):
    text: str
    context: Dict[str, Any] = {}


def _read_json(path: Path, default: Any) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return copy.deepcopy(default)


def _write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp.replace(path)


def _scenario() -> Dict[str, Any]:
    data = _read_json(SCENARIO_PATH, {})
    if not isinstance(data, dict) or not data.get("alert"):
        raise HTTPException(status_code=500, detail="本地演示场景文件缺失或损坏")
    return data


def _load_config() -> Dict[str, Any]:
    data = _read_json(CONFIG_PATH, {})
    if not isinstance(data, dict):
        data = {}
    merged = copy.deepcopy(DEFAULT_CONFIG)
    for key in DEFAULT_CONFIG:
        if key in data:
            merged[key] = data[key]
    merged["config_file"] = str(CONFIG_PATH)
    merged["config_writable"] = True
    return merged


def _next_run_at(last_run_at: str, interval_min: int) -> str:
    try:
        last = datetime.fromisoformat(str(last_run_at))
        return (last + timedelta(minutes=max(1, int(interval_min)))).isoformat()
    except Exception:  # noqa: BLE001
        return ""


def _status_payload(scenario: Dict[str, Any], config: Dict[str, Any]) -> Dict[str, Any]:
    status = copy.deepcopy(scenario.get("status") or {})
    status["interval_min"] = int(config.get("patrol_interval_min") or status.get("interval_min") or 10)
    status["rule_interval_min"] = int(
        config.get("patrol_rule_interval_min") or status.get("rule_interval_min") or 60
    )
    status["enabled"] = bool(config.get("patrol_enabled", status.get("enabled", True)))
    status["next_run_at"] = _next_run_at(status.get("last_run_at") or "", status["interval_min"])
    status["demo"] = True
    status["mode"] = "local_replay"
    status["source"] = "local_replay"
    return status


def _settings_payload(scenario: Dict[str, Any], config: Dict[str, Any]) -> Dict[str, Any]:
    payload = copy.deepcopy(scenario.get("settings") or {})
    payload["env_label"] = str(config.get("env_label") or payload.get("env_label") or "本地演示")
    payload["patrol_enabled"] = bool(config.get("patrol_enabled", payload.get("patrol_enabled", True)))
    payload["patrol_interval_min"] = int(
        config.get("patrol_interval_min") or payload.get("patrol_interval_min") or 10
    )
    payload["patrol_rule_interval_min"] = int(
        config.get("patrol_rule_interval_min") or payload.get("patrol_rule_interval_min") or 60
    )
    payload["patrol_log_window"] = str(
        config.get("patrol_log_window") or payload.get("patrol_log_window") or "30m"
    )
    payload["demo_mode"] = True
    payload["source"] = "local_replay"
    payload["config_file"] = str(CONFIG_PATH)
    effective = dict(payload.get("runtime_effective") or {})
    effective.update(
        {
            "patrol_enabled": payload["patrol_enabled"],
            "patrol_interval_min": payload["patrol_interval_min"],
            "patrol_rule_interval_min": payload["patrol_rule_interval_min"],
            "patrol_log_window": payload["patrol_log_window"],
            "config_file": str(CONFIG_PATH),
        }
    )
    payload["runtime_effective"] = effective
    return payload


def _alert_payload(scenario: Dict[str, Any]) -> Dict[str, Any]:
    payload = copy.deepcopy(scenario.get("alert") or {})
    payload["demo"] = True
    payload["source"] = "local_replay"
    return payload


def _overview_payload(
    scenario: Dict[str, Any], config: Dict[str, Any], status: Dict[str, Any], settings_payload: Dict[str, Any]
) -> Dict[str, Any]:
    alert = scenario.get("alert") or {}
    event = copy.deepcopy(alert.get("event") or {})
    risk = alert.get("risk") or {}
    ai = alert.get("ai") or {}
    event["risk_level"] = risk.get("level") or "待评估"
    event["ai_stage"] = ai.get("status_key") or "none"
    event["needs_human"] = bool((alert.get("human_intervention") or {}).get("needed"))
    return {
        "duty": {
            "state": "值守中",
            "state_key": "active",
            "reason": "本地演示回放 · 自动值守运行中",
            "running": False,
            "scheduler_active": True,
            "patrol_enabled": True,
            "last_run_at": status.get("last_run_at") or "",
            "last_run_display": "12-11 14:04",
            "last_run_relative": "刚刚",
            "next_run_at": status.get("next_run_at") or "",
            "last_error": "",
            "coverage": {
                "services": settings_payload.get("monitored_services") or [],
                "service_count": len(settings_payload.get("monitored_services") or []),
                "patrol_interval_min": int(config.get("patrol_interval_min") or 10),
                "patrol_rule_interval_min": int(config.get("patrol_rule_interval_min") or 60),
                "patrol_log_window": settings_payload.get("patrol_log_window") or "30m",
                "notify_configured": True,
                "llm_ready": False,
            },
        },
        "workbench_kpis": {
            "ai_investigating": {"value": 0, "scope": "本地演示 · 当前运行中告警"},
            "ai_concluded": {"value": 1, "scope": "本地演示 · 已出结论 1 份"},
            "needs_human": {"value": 1, "scope": "本地演示 · 高风险待处理 1 条"},
            "median_conclusion": {"seconds": 42.5, "label": "42 秒", "sample_size": 1, "scope": "本地演示"},
        },
        "summary_metrics": {
            "scope_label": "本地演示",
            "auto_cases_deduped": 1,
            "auto_cases_done_deduped": 1,
            "notify_attempts": 1,
            "notify_sent": 1,
            "notify_failed": 0,
            "notify_success_rate": 100,
            "notify_success_rate_label": "100%",
            "escalated_count": 0,
        },
        "queue_counts": {"needs_human": 1, "running": 0, "concluded": 1, "all": 1},
        "kpis": {
            "pending": 1,
            "severe": 1,
            "severe_total": 1,
            "today_triggered": 1,
            "today_recovered": 0,
        },
        "trend": [],
        "pending_alerts": [event],
        "events": [event],
        "level_counts": {"critical": 1, "severe": 0, "warning": 0, "info": 0, "total": 1},
        "risk_counts": {"high": 1, "medium": 0, "low": 0, "insufficient": 0, "pending": 0},
        "services": settings_payload.get("all_services") or [],
        "meta": {
            "env": "local",
            "env_label": "本地演示",
            "patrol_enabled": True,
            "patrol_running": False,
            "last_run_at": status.get("last_run_at") or "",
            "next_run_at": status.get("next_run_at") or "",
            "demo_mode": True,
            "source": "local_replay",
            "duty_state": "值守中",
            "duty_state_key": "active",
        },
    }


def _logs_payload(
    scenario: Dict[str, Any],
    level: str = "",
    range_key: str = "30m",
    keyword: str = "",
    service: str = "",
) -> Dict[str, Any]:
    base = copy.deepcopy(scenario.get("logs") or {})
    items: List[Dict[str, Any]] = list(base.get("items") or [])
    filtered = items
    if level and level not in ("全部", "全部级别", "ALL"):
        filtered = [item for item in filtered if str(item.get("level") or "").upper() == level.upper()]
    if service and service not in ("全部服务", "all", "ALL"):
        filtered = [item for item in filtered if service in str(item.get("service") or "")]
    if keyword:
        needle = keyword.lower()
        filtered = [
            item
            for item in filtered
            if needle in (str(item.get("summary") or "") + " " + str(item.get("raw_log") or "")).lower()
        ]
    total = len(filtered)
    page_size = int(base.get("page_size") or 10)
    return {
        "source": "replay",
        "notice": "本地演示回放，未查询线上日志",
        "demo": True,
        "query": {
            "level": level or "全部级别",
            "range": range_key,
            "keyword": keyword,
            "service": service or "全部服务",
        },
        "total": total,
        "all_total": int(base.get("all_total") or len(items)),
        "page": 1,
        "page_size": page_size,
        "total_pages": max(1, (total + page_size - 1) // page_size),
        "services": base.get("services") or [],
        "levels": base.get("levels") or ["ERROR", "WARN", "INFO", "DEBUG"],
        "distribution": base.get("distribution") or [],
        "items": filtered[:page_size],
        "highlight_id": "",
        "highlight_found": False,
        "applied_from": "",
        "applied_to": "",
        "signature": "pay-gateway-timeout-demo",
    }


def _apply_settings(payload: DemoGeneralSettingsPayload) -> Dict[str, Any]:
    current = _load_config()
    previous = dict(current)
    if payload.env_label is not None and payload.env_label.strip():
        current["env_label"] = payload.env_label.strip()[:30]
    if payload.patrol_enabled is not None:
        current["patrol_enabled"] = bool(payload.patrol_enabled)
    if payload.patrol_interval_min is not None:
        try:
            current["patrol_interval_min"] = max(1, min(int(payload.patrol_interval_min), 1440))
        except Exception:  # noqa: BLE001
            raise HTTPException(status_code=400, detail="巡检间隔必须是 1-1440 的整数")
    if payload.patrol_rule_interval_min is not None:
        try:
            current["patrol_rule_interval_min"] = max(
                1, min(int(payload.patrol_rule_interval_min), 1440)
            )
        except Exception:  # noqa: BLE001
            raise HTTPException(status_code=400, detail="对账间隔必须是 1-1440 的整数")
    if payload.patrol_log_window is not None and payload.patrol_log_window.strip():
        current["patrol_log_window"] = payload.patrol_log_window.strip()[:12]
    current["source"] = "local_demo"
    current["updated_at"] = datetime.now().astimezone().isoformat(timespec="seconds")
    _write_json(
        CONFIG_PATH,
        {key: value for key, value in current.items() if key not in ("config_file", "config_writable")},
    )
    return {"previous": previous, "current": _load_config()}


def _chat_context(scenario: Dict[str, Any]) -> Dict[str, Any]:
    alert = scenario.get("alert") or {}
    event = alert.get("event") or {}
    return {
        "signature": event.get("signature") or "pay-gateway-timeout-demo",
        "case_id": event.get("case_id") or "c-pay-20261211",
        "title": event.get("title") or "支付接口超时",
        "service": event.get("service") or "payment-gateway",
        "source": "local_replay",
    }


def _chat_response(
    intent: str,
    reply: str,
    bubble: str,
    action: Optional[Dict[str, Any]] = None,
    extra: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    scenario = _scenario()
    payload: Dict[str, Any] = {
        "ok": True,
        "intent": intent,
        "reply": reply,
        "bubble": bubble,
        "action": action,
        "context": _chat_context(scenario),
        "source": "local_replay",
    }
    if extra:
        payload.update(extra)
    return payload


def _parse_chat(text: str) -> Dict[str, Any]:
    raw = (text or "").strip()
    lowered = raw.lower()
    if not raw:
        return _chat_response("empty", "可以说一句要查什么。", "我在听。")

    config = _load_config()
    interval = int(config.get("patrol_interval_min") or 10)
    scenario = _scenario()
    alert = scenario.get("alert") or {}
    risk = alert.get("risk") or {}

    # 日志优先：避免“最近 30 分钟”被间隔指令误判。
    if "日志" in raw or "error" in lowered or "错误" in raw:
        range_key = "30m"
        match = re.search(r"(?:最近|近)?\s*(\d+)\s*分钟", raw)
        if match:
            range_key = "%dm" % max(1, int(match.group(1)))
        level = "ERROR"
        if "warn" in lowered or "警告" in raw:
            level = "WARN"
        if "全部" in raw:
            level = ""
        return _chat_response(
            "logs",
            "已按“最近 %s 分钟 · %s”打开本地日志回放，共 6 条 ERROR。"
            % (range_key.replace("m", ""), level or "全部级别"),
            "日志打开了，都是本地回放。",
            {
                "type": "open_logs",
                "query": {
                    "level": level,
                    "range": range_key,
                    "keyword": "",
                    "service": "",
                },
            },
        )

    if ("间隔" in raw or "巡检" in raw) and re.search(r"\d+\s*分钟", raw):
        match = re.search(r"(\d+)\s*分钟", raw)
        target = int(match.group(1)) if match else interval
        if target == interval:
            return _chat_response(
                "setting_already",
                "当前巡检间隔已经是 %d 分钟。" % interval,
                "现在就是 %d 分钟。要演示修改，可以先重置本地演示配置。" % interval,
                {"type": "open_demo_panel"},
            )
        return _chat_response(
            "setting_confirm",
            "当前巡检间隔 %d 分钟。改为 %d 分钟？" % (interval, target),
            "当前 %d 分钟，改成 %d 分钟？" % (interval, target),
            {
                "type": "confirm_interval",
                "key": "patrol_interval_min",
                "label": "巡检间隔",
                "unit": "分钟",
                "current": interval,
                "target": target,
                "file": str(CONFIG_PATH),
            },
        )

    if "高风险" in raw and ("为什么" in raw or "依据" in raw or "判" in raw):
        return _chat_response(
            "risk",
            "判高风险：支付成功率下降 7.4 个百分点，37 笔请求超时。",
            "因为支付成功率和 37 笔超时，所以判高风险。",
            {"type": "open_risk"},
        )

    if "证据" in raw or "案卷" in raw or "排查详情" in raw:
        return _chat_response(
            "evidence",
            "已打开“支付接口超时”的排查证据，共 5 条。",
            "证据在这里，日志、代码和库都查过了。",
            {"type": "open_evidence"},
            {"evidence_count": len((alert.get("ai") or {}).get("evidences") or [])},
        )

    if "策略" in raw or "值守" in raw:
        return _chat_response(
            "strategy",
            "值守策略已打开。当前日志巡检 %d 分钟，对账巡检 60 分钟。" % interval,
            "值守策略在这里。",
            {"type": "open_strategy"},
        )

    if "高风险事件" in raw or ("事件" in raw and ("看" in raw or "查" in raw)):
        return _chat_response(
            "events",
            "已打开高风险事件列表，当前事件排在第一。",
            "高风险事件就这几条。",
            {"type": "open_events"},
        )

    if "重播" in raw or "再演示" in raw or "演示一次" in raw:
        return _chat_response(
            "replay",
            "正在重播“支付接口超时”演示。",
            "好，我再演一遍。",
            {"type": "replay"},
        )

    if "静音" in raw or "声音" in raw:
        return _chat_response(
            "mute",
            "可以点右上角“静音”，提示音和语音会一起关闭。",
            "右上角的静音能一起关掉提示音和语音。",
            {"type": "toggle_mute"},
        )

    if "重置" in raw:
        return _chat_response(
            "reset",
            "已重置本地演示配置，巡检间隔回到 10 分钟。",
            "配置重置好了。",
            {"type": "reset_demo"},
        )

    if "本地演示" in raw or "数据源" in raw:
        return _chat_response(
            "demo",
            "当前为本地回放：钉钉结果是回放，配置写入独立演示文件。",
            "现在用的是本地回放数据。",
            {"type": "open_demo_panel"},
        )

    return _chat_response(
        "unsupported",
        "本轮支持：查看排查证据、为什么判高风险、搜最近 30 分钟的 ERROR 日志、查看值守策略、把巡检间隔改成 5 分钟。",
        "我还只会这几句，点下面的快捷指令试试。",
        {"type": "show_supported"},
    )


@router.get("/pet", include_in_schema=False)
async def pet_page():
    return FileResponse(str(settings.web_dir / "pet.html"))


@router.get("/api/pet/demo/bootstrap")
async def pet_bootstrap():
    scenario = _scenario()
    config = _load_config()
    status = _status_payload(scenario, config)
    settings_payload = _settings_payload(scenario, config)
    return {
        "demo": True,
        "mode": "local_replay",
        "scenario_id": scenario.get("id"),
        "clock": scenario.get("clock") or {},
        "steps": scenario.get("steps") or [],
        "status": status,
        "settings": settings_payload,
        "overview": _overview_payload(scenario, config, status, settings_payload),
        "alert": _alert_payload(scenario),
        "logs": _logs_payload(scenario, level="ERROR", range_key="30m"),
        "high_risk_events": scenario.get("high_risk_events") or [],
        "upstream": scenario.get("upstream") or {},
        "attribution": scenario.get("attribution") or {},
        "config_path": str(CONFIG_PATH),
    }


@router.get("/api/pet/demo/patrol/status")
async def pet_patrol_status():
    scenario = _scenario()
    return _status_payload(scenario, _load_config())


@router.get("/api/pet/demo/platform/patrol/status")
async def pet_platform_patrol_status():
    scenario = _scenario()
    return _status_payload(scenario, _load_config())


@router.get("/api/pet/demo/platform/overview")
async def pet_platform_overview(hours: int = Query(24, ge=1, le=168)):
    scenario = _scenario()
    config = _load_config()
    status = _status_payload(scenario, config)
    settings_payload = _settings_payload(scenario, config)
    payload = _overview_payload(scenario, config, status, settings_payload)
    payload["query"] = {"hours": hours}
    return payload


@router.get("/api/pet/demo/platform/alerts/{signature}")
async def pet_platform_alert(signature: str):
    scenario = _scenario()
    alert = _alert_payload(scenario)
    if signature != (alert.get("event") or {}).get("signature"):
        raise HTTPException(status_code=404, detail="本地演示中没有该告警签名")
    return alert


@router.get("/api/pet/demo/platform/logs")
async def pet_platform_logs(
    service: str = "",
    level: str = "",
    keyword: str = "",
    range_key: str = Query("30m", alias="range"),
):
    return _logs_payload(_scenario(), level=level, range_key=range_key, keyword=keyword, service=service)


@router.get("/api/pet/demo/platform/settings/general")
async def pet_platform_settings_general():
    scenario = _scenario()
    return _settings_payload(scenario, _load_config())


@router.put("/api/pet/demo/platform/settings/general")
async def pet_platform_update_settings(payload: DemoGeneralSettingsPayload):
    changed = _apply_settings(payload)
    scenario = _scenario()
    return {
        "ok": True,
        "isolated": True,
        "demo": True,
        "file": str(CONFIG_PATH),
        "previous": changed["previous"],
        "current": changed["current"],
        "settings": _settings_payload(scenario, changed["current"]),
        "message": "已写入隔离的本地演示配置，不影响 /api/platform 的真实设置。",
    }


@router.post("/api/pet/demo/chat")
async def pet_chat(req: PetChatReq):
    return _parse_chat(req.text)


@router.post("/api/pet/demo/reset")
async def pet_reset():
    _write_json(CONFIG_PATH, dict(RESET_CONFIG))
    scenario = _scenario()
    return {
        "ok": True,
        "file": str(CONFIG_PATH),
        "settings": _settings_payload(scenario, _load_config()),
        "message": "本地演示配置已重置。",
    }
