"""智诊平台自身运行时日志与指标记录模块。

落盘三类按天自动轮转的日志（默认 data/logs/，保留天数由 ZHIZHEN_LOG_KEEP_DAYS 控制）：
1. app.log        — 应用运行主日志（同步输出 stdout，兼容 Docker / systemd）
2. access.log     — HTTP API 与页面访问日志（含状态码与毫秒耗时）
3. metrics.jsonl  — 结构化 JSONL 指标流（LLM token/耗时、工具调用、巡检汇总、对话意图、仓库同步）
"""

import json
import logging
import sys
import threading
import time
from datetime import datetime
from logging.handlers import TimedRotatingFileHandler
from pathlib import Path
from typing import Any, Dict

from .config import settings
from .patrol.util import BEIJING
from .redact import redact

_INIT_LOCK = threading.Lock()
_INITIALIZED_DIR: str = ""


class _BeijingFormatter(logging.Formatter):
    def formatTime(self, record, datefmt=None):
        dt = datetime.fromtimestamp(record.created, BEIJING)
        if datefmt:
            return dt.strftime(datefmt)
        return dt.strftime("%Y-%m-%d %H:%M:%S")


class _RedactingFilter(logging.Filter):
    def filter(self, record):
        if isinstance(record.msg, str) and not record.args:
            record.msg = redact(record.msg)
        return True


def _make_daily_handler(path: Path, backup_count: int, formatter: logging.Formatter) -> TimedRotatingFileHandler:
    path.parent.mkdir(parents=True, exist_ok=True)
    handler = TimedRotatingFileHandler(
        filename=str(path),
        when="midnight",
        interval=1,
        backupCount=max(1, int(backup_count)),
        encoding="utf-8",
    )
    handler.suffix = "%Y-%m-%d"
    handler.setFormatter(formatter)
    return handler


def setup_logging() -> Path:
    """幂等初始化应用日志、访问日志与结构化指标日志。"""
    global _INITIALIZED_DIR
    logs_dir = settings.logs_dir.resolve()
    key = str(logs_dir)
    with _INIT_LOCK:
        if _INITIALIZED_DIR == key and logs_dir.is_dir():
            return logs_dir
        logs_dir.mkdir(parents=True, exist_ok=True)
        keep_days = max(1, int(getattr(settings, "log_keep_days", 30) or 30))
        level_name = str(getattr(settings, "log_level", "INFO") or "INFO").upper()
        level = getattr(logging, level_name, logging.INFO)

        text_fmt = _BeijingFormatter("%(asctime)s [%(levelname)s] %(name)s - %(message)s")
        raw_fmt = logging.Formatter("%(message)s")

        # 1. 应用主日志：app.* 统一写入 app.log + stdout
        app_logger = logging.getLogger("app")
        app_logger.setLevel(level)
        app_logger.propagate = False
        app_logger.handlers.clear()
        app_file = _make_daily_handler(logs_dir / "app.log", keep_days, text_fmt)
        app_file.addFilter(_RedactingFilter())
        app_stream = logging.StreamHandler(sys.stdout)
        app_stream.setFormatter(text_fmt)
        app_stream.addFilter(_RedactingFilter())
        app_logger.addHandler(app_file)
        app_logger.addHandler(app_stream)

        # 2. HTTP 访问日志：access.log（按天轮转）
        access_logger = logging.getLogger("zhizhen.access")
        access_logger.setLevel(logging.INFO)
        access_logger.propagate = False
        access_logger.handlers.clear()
        access_logger.addHandler(_make_daily_handler(logs_dir / "access.log", keep_days, text_fmt))

        # 3. 结构化指标流：metrics.jsonl（按天轮转，每行一条 JSON）
        metrics_logger = logging.getLogger("zhizhen.metrics")
        metrics_logger.setLevel(logging.INFO)
        metrics_logger.propagate = False
        metrics_logger.handlers.clear()
        metrics_logger.addHandler(_make_daily_handler(logs_dir / "metrics.jsonl", keep_days, raw_fmt))

        _INITIALIZED_DIR = key
        app_logger.info(
            "智诊运行日志已初始化: dir=%s, keep_days=%d, level=%s",
            logs_dir,
            keep_days,
            level_name,
        )
        return logs_dir


def log_access(method: str, path: str, status_code: int, duration_ms: float, client: str = "") -> None:
    setup_logging()
    access_logger = logging.getLogger("zhizhen.access")
    access_logger.info(
        "%s %s -> %d (%.1f ms) client=%s",
        method,
        redact(path)[:200],
        int(status_code),
        float(duration_ms),
        client or "-",
    )


def record_metric(event: str, **fields: Any) -> None:
    """记录一条结构化 JSONL 指标，自动加时间戳与脱敏；失败不阻断业务。"""
    try:
        setup_logging()
        payload: Dict[str, Any] = {
            "ts": datetime.fromtimestamp(time.time(), BEIJING).isoformat(timespec="milliseconds"),
            "event": str(event),
        }
        for key, value in fields.items():
            if value is None:
                continue
            if isinstance(value, str):
                payload[key] = redact(value)[:300]
            elif isinstance(value, (int, float, bool)):
                payload[key] = value
            else:
                payload[key] = redact(str(value))[:300]
        logging.getLogger("zhizhen.metrics").info(
            json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
        )
    except Exception:  # noqa: BLE001
        pass
