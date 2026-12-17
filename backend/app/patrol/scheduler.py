"""持久化巡检调度器：默认每 4 小时按北京时间固定整点（00/04/08/12/16/20 点）执行。"""

import asyncio
import time
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from ..config import settings
from . import engine
from .state import PatrolState
from .util import BEIJING, atomic_write_json, iso_to_ts, now_dt, now_iso, read_json, ts_to_iso

_task = None


def _state_path() -> Path:
    return settings.patrol_dir / "schedule_state.json"


def _load_schedule_state() -> Dict[str, Any]:
    data = read_json(_state_path(), {})
    return data if isinstance(data, dict) else {}


def _save_schedule_state(data: Dict[str, Any]) -> None:
    atomic_write_json(_state_path(), data)


def _supports_fixed_slots(interval_min: int) -> bool:
    return interval_min > 0 and 1440 % interval_min == 0


def fixed_slot_labels(interval_min: Optional[int] = None) -> List[str]:
    step = max(1, min(int(interval_min or settings.patrol_interval_min or 240), 1440))
    if not _supports_fixed_slots(step):
        return []
    labels = []
    minute = 0
    while minute < 1440:
        labels.append("%02d:%02d" % (minute // 60, minute % 60))
        minute += step
    return labels


def current_and_next_slot(
    now: Optional[datetime] = None,
    interval_min: Optional[int] = None,
) -> Tuple[datetime, datetime]:
    """返回北京时间下当前已到整点槽位与下一个整点槽位。"""
    moment = (now or now_dt()).astimezone(BEIJING)
    step = max(1, min(int(interval_min or settings.patrol_interval_min or 240), 1440))
    day_start = moment.replace(hour=0, minute=0, second=0, microsecond=0)
    elapsed_min = int((moment - day_start).total_seconds() // 60)
    slot_idx = elapsed_min // step
    cur_slot = day_start + timedelta(minutes=slot_idx * step)
    nxt_slot = cur_slot + timedelta(minutes=step)
    return cur_slot, nxt_slot


def _effective_mode(interval_min: Optional[int] = None) -> str:
    step = max(1, min(int(interval_min or settings.patrol_interval_min or 240), 1440))
    if getattr(settings, "patrol_schedule_mode", "fixed_slots") == "fixed_slots" and _supports_fixed_slots(step):
        return "fixed_slots"
    return "interval"


def _last_persisted_ts(sched_state: Dict[str, Any]) -> Tuple[float, float]:
    """返回 (last_slot_ts, last_auto_run_ts)，必要时回退读 PatrolState 最近一次巡检。"""
    slot_ts = iso_to_ts(sched_state.get("last_slot_at"))
    run_ts = iso_to_ts(sched_state.get("last_auto_run_at"))
    if run_ts <= 0:
        try:
            last = PatrolState().last_run()
            run_ts = iso_to_ts(last.get("t"))
        except Exception:  # noqa: BLE001
            run_ts = 0.0
    if slot_ts <= 0 and run_ts > 0:
        # 首次升级到固定整点时，若最近一次巡检已落在本槽位内，则视为本槽位已执行
        step = max(1, min(int(settings.patrol_interval_min or 240), 1440))
        if _supports_fixed_slots(step):
            last_dt = datetime.fromtimestamp(run_ts, BEIJING)
            last_slot, _ = current_and_next_slot(last_dt, step)
            slot_ts = last_slot.timestamp()
    return slot_ts, run_ts


def compute_next_run_iso(now: Optional[datetime] = None) -> str:
    moment = (now or now_dt()).astimezone(BEIJING)
    step = max(1, min(int(settings.patrol_interval_min or 240), 1440))
    mode = _effective_mode(step)
    sched_state = _load_schedule_state()
    last_slot_ts, last_run_ts = _last_persisted_ts(sched_state)

    if mode == "fixed_slots":
        cur_slot, nxt_slot = current_and_next_slot(moment, step)
        if last_slot_ts < cur_slot.timestamp():
            # 当前槽位尚未跑，启用状态下很快会补跑，状态栏显示即将执行或当前槽位
            return cur_slot.isoformat(timespec="seconds") if not settings.patrol_enabled else moment.isoformat(timespec="seconds")
        return nxt_slot.isoformat(timespec="seconds")

    if last_run_ts > 0:
        target = last_run_ts + step * 60
        if target > moment.timestamp():
            return ts_to_iso(target)
    return moment.isoformat(timespec="seconds")


def get_schedule_info() -> Dict[str, Any]:
    step = max(1, min(int(settings.patrol_interval_min or 240), 1440))
    mode = _effective_mode(step)
    sched_state = _load_schedule_state()
    return {
        "mode": mode,
        "interval_min": step,
        "slots": fixed_slot_labels(step) if mode == "fixed_slots" else [],
        "last_slot_at": sched_state.get("last_slot_at") or "",
        "last_auto_run_at": sched_state.get("last_auto_run_at") or "",
        "next_run_at": compute_next_run_iso(),
    }


def _should_run_now(now: Optional[datetime] = None) -> Tuple[bool, Optional[datetime], str]:
    """判定当前是否应触发自动巡检；返回 (should_run, slot_dt, mode)。"""
    moment = (now or now_dt()).astimezone(BEIJING)
    step = max(1, min(int(settings.patrol_interval_min or 240), 1440))
    mode = _effective_mode(step)
    sched_state = _load_schedule_state()
    last_slot_ts, last_run_ts = _last_persisted_ts(sched_state)

    if mode == "fixed_slots":
        cur_slot, _ = current_and_next_slot(moment, step)
        if last_slot_ts < cur_slot.timestamp():
            return True, cur_slot, mode
        return False, cur_slot, mode

    if last_run_ts <= 0 or (moment.timestamp() - last_run_ts) >= step * 60:
        return True, None, mode
    return False, None, mode


async def _loop():
    # 应用启动留出 5 秒缓冲
    await asyncio.sleep(5)
    while True:
        try:
            due, slot_dt, mode = _should_run_now()
            if due:
                # 固定 4 小时一轮时，日志与对账规则统一在本轮执行（各条规则仍受自身 interval_min 节流）
                result = await engine.run_once("all")
                if not result.get("skipped"):
                    state = _load_schedule_state()
                    state["mode"] = mode
                    state["last_auto_run_at"] = now_iso()
                    if slot_dt is not None:
                        state["last_slot_at"] = slot_dt.isoformat(timespec="seconds")
                    state["last_result_ok"] = bool(result.get("ok"))
                    _save_schedule_state(state)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            engine.set_last_error("调度循环异常: %s" % exc)
        await asyncio.sleep(30)


def is_scheduler_active():
    return _task is not None and not _task.done()


def health():
    """Return whether the configured schedule can actually run right now."""
    enabled = bool(settings.patrol_enabled and not settings.demo_mode)
    active = is_scheduler_active()
    now = now_dt().astimezone(BEIJING)
    step = max(1, min(int(settings.patrol_interval_min or 240), 1440))
    overdue = False
    overdue_since = ""
    reason = ""
    if enabled:
        if not active:
            overdue = True
            overdue_since = settings.patrol_schedule_mode
            reason = "scheduler_not_running"
        elif not engine.is_running():
            state = _load_schedule_state()
            if _effective_mode(step) == "fixed_slots":
                cur_slot, _ = current_and_next_slot(now, step)
                last_slot = iso_to_ts(state.get("last_slot_at"))
                age = now.timestamp() - cur_slot.timestamp()
                if last_slot < cur_slot.timestamp() and age > settings.patrol_overdue_grace_sec:
                    overdue = True
                    overdue_since = cur_slot.isoformat(timespec="seconds")
                    reason = "slot_overdue"
            else:
                last_run_ts, _ = _last_persisted_ts(state)
                due_ts = last_run_ts + step * 60
                if last_run_ts > 0 and now.timestamp() > due_ts + settings.patrol_overdue_grace_sec:
                    overdue = True
                    overdue_since = ts_to_iso(due_ts)
                    reason = "interval_overdue"
    return {
        "enabled": enabled,
        "active": active,
        "overdue": overdue,
        "overdue_since": overdue_since,
        "overdue_reason": reason,
    }


async def start_scheduler():
    global _task
    if settings.demo_mode or not settings.patrol_enabled:
        return
    if _task is not None and not _task.done():
        return
    _task = asyncio.create_task(_loop())


async def stop_scheduler():
    global _task
    if _task is None:
        return
    _task.cancel()
    try:
        await _task
    except asyncio.CancelledError:
        pass
    except Exception:  # noqa: BLE001
        pass
    _task = None


async def sync_scheduler():
    """根据当前 settings.patrol_enabled 与 demo_mode 同步调度器启停状态。"""
    if settings.demo_mode or not settings.patrol_enabled:
        await stop_scheduler()
        return False
    await start_scheduler()
    return is_scheduler_active()
