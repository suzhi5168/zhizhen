import json
import logging
import time

from .config import settings
from .models import Case

logger = logging.getLogger(__name__)


class CaseStore:
    def __init__(self):
        settings.cases_dir.mkdir(parents=True, exist_ok=True)
        self.cases = {}
        self.load_all()

    def create(self, question, module="auto_patrol", audience="dev"):
        case_id = "c%s" % int(time.time() * 1000)
        while case_id in self.cases:
            case_id = "c%s" % (int(case_id[1:]) + 1)
        case = Case(case_id, question, module=module, audience=audience)
        case.on_event = lambda: self.save(case)
        self.cases[case_id] = case
        self.save(case)
        return case

    def get(self, case_id):
        if case_id in self.cases:
            return self.cases.get(case_id)
        if not case_id or "/" in str(case_id) or "\\" in str(case_id) or ".." in str(case_id):
            return None
        path = settings.cases_dir / (str(case_id) + ".json")
        if not path.is_file():
            return None
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            case = Case.from_dict(data)
            case.on_event = lambda c=case: self.save(c)
            self.cases[case.id] = case
            return case
        except Exception:  # noqa: BLE001
            return None

    def save(self, case):
        try:
            path = settings.cases_dir / (case.id + ".json")
            path.write_text(json.dumps(case.to_dict(), ensure_ascii=False), encoding="utf-8")
        except Exception:  # noqa: BLE001
            pass
        try:
            from .archive.writer import archive_case

            archive_case(case.to_dict())
        except Exception as exc:  # noqa: BLE001
            logger.warning("案卷归档写入失败 %s：%s", case.id, exc)

    def load_all(self):
        try:
            paths = sorted(settings.cases_dir.glob("*.json"))[-50:]
        except Exception:  # noqa: BLE001
            return
        for path in paths:
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
                case = Case.from_dict(data)
                case.on_event = lambda c=case: self.save(c)
                self.cases[case.id] = case
            except Exception:  # noqa: BLE001
                continue

    def list_summaries(self):
        items = [case.summary() for case in self.cases.values()]
        items.sort(key=lambda item: item["created_at"], reverse=True)
        return items[:50]

    def recover_stale_running(self):
        """服务启动时回收上次进程意外中断滞留在 running 状态的僵尸案卷。"""
        recovered = []
        try:
            paths = sorted(settings.cases_dir.glob("*.json"))
        except Exception:  # noqa: BLE001
            return recovered
        for path in paths:
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
            except Exception:  # noqa: BLE001
                continue
            if data.get("status") not in ("running", "created"):
                continue
            cid = str(data.get("id") or path.stem)
            case = self.cases.get(cid) or Case.from_dict(data)
            case.on_event = lambda c=case: self.save(c)
            self.cases[case.id] = case
            if case.status == "created" and case.source == "patrol" and case.trigger_type == "auto" and case.alert_signature:
                continue
            case.status = "error"
            if not case.conclusion:
                case.conclusion = "服务重启导致上次排查任务中断，可点击「深度排查一次」重新排查"
            try:
                from . import alert_lifecycle

                alert_lifecycle.finish_run(case, "error", "service_restart")
            except Exception as exc:  # noqa: BLE001
                logger.warning("回收中断排查轮次失败 %s：%s", case.id, exc)
            case.emit("error", {"message": case.conclusion, "interrupted": True})
            self.save(case)
            recovered.append(case.id)
        if recovered:
            logger.info("启动自愈：已回收 %d 份中断滞留案卷: %s", len(recovered), ", ".join(recovered))
        return recovered
