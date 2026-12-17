import json
import os
from pathlib import Path
from typing import Any, Dict

import yaml
from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent  # zhizhen/backend
PROJECT_ROOT = BASE_DIR.parent  # zhizhen/
load_dotenv(BASE_DIR / ".env")


def _env(name: str, default: str = "") -> str:
    value = os.getenv(name)
    if value is None:
        return default
    return value.strip()


def _env_int(name: str, default: int) -> int:
    try:
        return int(_env(name, str(default)) or default)
    except Exception:  # noqa: BLE001
        return default


def _env_bool(name: str, default: bool = False) -> bool:
    value = _env(name, "1" if default else "0").lower()
    return value in ("1", "true", "yes", "on")


def _load_secrets_yaml(config_dir: Path) -> Dict[str, Any]:
    path = config_dir / "secrets.yaml"
    if not path.is_file():
        return {}
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:  # noqa: BLE001
        return {}


def _secret_value(secrets: Dict[str, Any], *keys: str) -> str:
    cur: Any = secrets
    for key in keys:
        if not isinstance(cur, dict):
            return ""
        cur = cur.get(key)
    text = str(cur or "").strip()
    if text in ("", "待填", "REPLACE_ME", "YOUR_TOKEN", "YOUR_PASSWORD"):
        return ""
    return text


def _resolve_dir(env_name: str, default_path: Path) -> Path:
    raw = _env(env_name)
    if not raw:
        return default_path.resolve()
    p = Path(raw).expanduser()
    return p.resolve() if p.is_absolute() else (PROJECT_ROOT / p).resolve()


class Settings:
    def __init__(self) -> None:
        self.project_root = PROJECT_ROOT.resolve()
        self.config_dir = _resolve_dir("ZHIZHEN_CONFIG_DIR", self.project_root / "config")
        secrets = _load_secrets_yaml(self.config_dir)

        self.deepseek_api_key = _env("DEEPSEEK_API_KEY") or _secret_value(secrets, "llm", "deepseek_api_key")
        self.deepseek_base_url = _env("DEEPSEEK_BASE_URL", "https://api.deepseek.com")
        self.model_smart = _env("MODEL_SMART", "deepseek-chat")
        self.model_fast = _env("MODEL_FAST", "deepseek-chat")
        self.investigation_backend = _env("INVESTIGATION_BACKEND", "opencode")
        self.opencode_bin = _env("OPENCODE_BIN", "opencode")
        self.opencode_model = _env("OPENCODE_MODEL", "deepseek/deepseek-flash#max")
        self.opencode_api_key = _env("OPENCODE_DEEPSEEK_API_KEY") or self.deepseek_api_key
        self.ops_bin = _resolve_dir("ZHIZHEN_OPS_BIN", self.project_root.parent / "ops" / "ops")

        # 独立数据源环境名（兼容旧 OPS_DB_ENV / OPS_LOG_ENV 环境变量）
        self.db_env = _env("DB_ENV") or _env("OPS_DB_ENV", "prod")
        self.log_env = _env("LOG_ENV") or _env("OPS_LOG_ENV", "prod")

        self.max_evidence_agents = max(1, min(_env_int("MAX_EVIDENCE_AGENTS", 4), 6))
        self.max_tool_rounds = max(1, min(_env_int("MAX_TOOL_ROUNDS", 6), 10))
        # 单次模型请求上限与整条排查的协作式预算。到期后不再发起新的查询。
        self.llm_request_timeout_sec = max(15, min(_env_int("LLM_REQUEST_TIMEOUT_SEC", 180), 600))
        self.llm_max_retries = max(0, min(_env_int("LLM_MAX_RETRIES", 1), 4))
        self.investigation_auto_budget_sec = max(
            60, min(_env_int("INVESTIGATION_AUTO_BUDGET_SEC", 1800), 7200)
        )
        self.investigation_chat_budget_sec = max(
            60, min(_env_int("INVESTIGATION_CHAT_BUDGET_SEC", 1200), 7200)
        )

        # 持久化数据目录：默认沿用 backend/data 以保留既有归档与案卷；部署时可用 ZHIZHEN_DATA_DIR 统一挂载
        env_data = _env("ZHIZHEN_DATA_DIR")
        if env_data:
            p = Path(env_data).expanduser()
            self.data_dir = p.resolve() if p.is_absolute() else (self.project_root / p).resolve()
        else:
            self.data_dir = (BASE_DIR / "data").resolve()

        self.web_dir = (BASE_DIR / "web").resolve()
        self.cases_dir = self.data_dir / "cases"
        self.patrol_dir = self.data_dir / "patrol"
        self.demo_dir = self.data_dir / "demo"

        # 智诊自有知识库、排查归档与运行日志目录（脱离外部 robam 目录）
        self.knowledge_dir = _resolve_dir("ZHIZHEN_KNOWLEDGE_DIR", self.project_root / "data" / "knowledge")
        self.records_dir = _resolve_dir("ZHIZHEN_RECORDS_DIR", self.project_root / "data" / "records")
        self.logs_dir = _resolve_dir("ZHIZHEN_LOGS_DIR", self.data_dir / "logs")
        self.log_keep_days = max(1, min(_env_int("ZHIZHEN_LOG_KEEP_DAYS", 30), 3650))
        self.log_level = _env("ZHIZHEN_LOG_LEVEL", "INFO").upper()

        # 值守与每 4 小时巡检配置
        self.patrol_enabled = _env_bool("PATROL_ENABLED", True)
        raw_sched = _env("PATROL_SCHEDULE_MODE", "fixed_slots").lower()
        self.patrol_schedule_mode = raw_sched if raw_sched in ("fixed_slots", "interval") else "fixed_slots"
        self.patrol_interval_min = max(1, min(_env_int("PATROL_INTERVAL_MIN", 240), 1440))
        self.patrol_rule_interval_min = max(1, min(_env_int("PATROL_RULE_INTERVAL_MIN", 240), 1440))
        self.patrol_log_window = _env("PATROL_LOG_WINDOW", "4h15m") or "4h15m"
        self.patrol_log_slice_min = max(0, min(_env_int("PATROL_LOG_SLICE_MIN", 60), 1440))
        self.patrol_log_limit = max(200, min(_env_int("PATROL_LOG_LIMIT", 500), 500))
        self.patrol_new_min = max(1, _env_int("PATROL_NEW_MIN", 3))
        self.patrol_ai_triage_limit = max(1, _env_int("PATROL_AI_TRIAGE_LIMIT", 15))
        self.patrol_auto_case = _env_bool("PATROL_AUTO_CASE", True)
        self.patrol_investigation_concurrency = max(1, _env_int("PATROL_INVESTIGATION_CONCURRENCY", 4))
        self.patrol_auto_sync_repos = _env_bool("PATROL_AUTO_SYNC_REPOS", True)
        # 同一告警类型在一次连续问题内复用诊断；失败重试和恢复判定单独控制。
        self.alert_auto_max_retries = max(0, min(_env_int("ALERT_AUTO_MAX_RETRIES", 2), 10))
        self.alert_auto_retry_min = max(0, min(_env_int("ALERT_AUTO_RETRY_MIN", 60), 1440))
        self.alert_resolve_after_min = max(60, min(_env_int("ALERT_RESOLVE_AFTER_MIN", 240), 10080))
        self.patrol_overdue_grace_sec = max(60, _env_int("PATROL_OVERDUE_GRACE_SEC", 600))
        self.monitored_services = [
            s.strip() for s in _env("MONITORED_SERVICES", "").split(",") if s.strip()
        ]
        self.notify_cooldown_hours = max(1, _env_int("NOTIFY_COOLDOWN_HOURS", 6))
        self.notify_on_conclusion = _env_bool("NOTIFY_ON_CONCLUSION", True)
        self.notify_rule_hits = _env_bool("NOTIFY_RULE_HITS", True)
        self.dingtalk_webhook = _env("DINGTALK_WEBHOOK") or _secret_value(secrets, "notify", "dingtalk_webhook")
        self.dingtalk_secret = _env("DINGTALK_SECRET") or _secret_value(secrets, "notify", "dingtalk_secret")
        self.public_base_url = _env("PUBLIC_BASE_URL", "http://localhost:5180").rstrip("/")
        self.demo_mode = _env_bool("DEMO_MODE", False)

        # 归档库：永久保存巡检轮次、告警、样本与案卷索引
        archive_path = _env("ARCHIVE_DB")
        if archive_path:
            path = Path(archive_path).expanduser()
            self.archive_db = path if path.is_absolute() else (BASE_DIR / path).resolve()
        else:
            self.archive_db = self.data_dir / "zhizhen.db"

        self.apply_platform_overrides()

    def apply_platform_overrides(self) -> None:
        """启动或保存配置时，将 platform/general_settings.json 同步到运行期 settings。"""
        path = self.data_dir / "platform" / "general_settings.json"
        if not path.exists():
            return
        try:
            saved = json.loads(path.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            return
        if not isinstance(saved, dict):
            return
        if "patrol_enabled" in saved:
            self.patrol_enabled = bool(saved["patrol_enabled"])
        if saved.get("patrol_schedule_mode") in ("fixed_slots", "interval"):
            self.patrol_schedule_mode = str(saved["patrol_schedule_mode"])
        if "patrol_interval_min" in saved:
            try:
                self.patrol_interval_min = max(1, min(int(saved["patrol_interval_min"]), 1440))
            except Exception:  # noqa: BLE001
                pass
        if "patrol_rule_interval_min" in saved:
            try:
                self.patrol_rule_interval_min = max(1, min(int(saved["patrol_rule_interval_min"]), 1440))
            except Exception:  # noqa: BLE001
                pass
        if isinstance(saved.get("patrol_log_window"), str) and saved["patrol_log_window"].strip():
            self.patrol_log_window = saved["patrol_log_window"].strip()
        if "patrol_log_slice_min" in saved:
            try:
                self.patrol_log_slice_min = max(0, min(int(saved["patrol_log_slice_min"]), 1440))
            except Exception:  # noqa: BLE001
                pass
        if "patrol_auto_case" in saved:
            self.patrol_auto_case = bool(saved["patrol_auto_case"])
        if "patrol_auto_sync_repos" in saved:
            self.patrol_auto_sync_repos = bool(saved["patrol_auto_sync_repos"])
        if isinstance(saved.get("monitored_services"), list):
            self.monitored_services = [
                str(s).strip() for s in saved["monitored_services"] if str(s).strip()
            ]
        if "notify_cooldown_hours" in saved:
            try:
                self.notify_cooldown_hours = max(1, min(int(saved["notify_cooldown_hours"]), 72))
            except Exception:  # noqa: BLE001
                pass
        if "notify_on_conclusion" in saved:
            self.notify_on_conclusion = bool(saved["notify_on_conclusion"])
        if "notify_rule_hits" in saved:
            self.notify_rule_hits = bool(saved["notify_rule_hits"])


settings = Settings()
