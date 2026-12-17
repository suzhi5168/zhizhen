"""主进程里创建好的 store / orchestrator / llm，供值守引擎、对话桌面与大肥鱼陪伴层复用。"""

import asyncio
from collections import OrderedDict
from contextlib import suppress
from uuid import UUID

from .. import alert_lifecycle

store = None
orchestrator = None
llm = None
_case_tasks = {}
_stopped_chat_turns = OrderedDict()


def configure(case_store, case_orchestrator, case_llm=None):
    global store, orchestrator, llm
    store = case_store
    orchestrator = case_orchestrator
    llm = case_llm


def start_case(case, chat_turn_id=None):
    try:
        turn_id = UUID(chat_turn_id) if isinstance(chat_turn_id, str) else None
    except ValueError:
        turn_id = None
    if turn_id in _stopped_chat_turns:
        case.status = "cancelled"
        try:
            alert_lifecycle.finish_run(case, "cancelled", "user_cancelled")
        except Exception:  # noqa: BLE001
            pass
        case.emit("cancelled", {"message": "用户已停止排查"})
        return

    task = asyncio.create_task(orchestrator.run(case))
    _case_tasks[case.id] = (task, turn_id)

    def forget(done):
        current = _case_tasks.get(case.id)
        if current and current[0] is done:
            _case_tasks.pop(case.id)

    task.add_done_callback(forget)


async def stop_case(case):
    if case.status == "cancelled":
        return True
    if case.status == "awaiting_user" and case.source == "manual":
        case.status = "cancelled"
        try:
            alert_lifecycle.finish_run(case, "cancelled", "user_cancelled")
        except Exception:  # noqa: BLE001
            pass
        case.emit("cancelled", {"message": "用户已停止排查"})
        return True
    entry = _case_tasks.get(case.id)
    task = entry[0] if entry else None
    if not (task and not task.done() and case.status in ("created", "running")):
        return False

    case.status = "cancelled"
    task.add_done_callback(lambda done: case.emit("cancelled", {"message": "用户已停止排查"}))
    task.cancel()
    with suppress(asyncio.CancelledError):
        await asyncio.shield(task)
    return True


async def stop_chat_turn(turn_id):
    _stopped_chat_turns[turn_id] = None
    _stopped_chat_turns.move_to_end(turn_id)
    if len(_stopped_chat_turns) > 256:
        _stopped_chat_turns.popitem(last=False)
    case_id = next((case_id for case_id, (_, origin) in _case_tasks.items() if origin == turn_id), None)
    if case_id:
        await stop_case(store.get(case_id))

