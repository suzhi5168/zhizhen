"""桥接智诊内置 skills/ 下的三套只读能力模块（日志、代码镜像、只读数据库）。"""

import logging
import os
import sys
import threading
import time
from typing import Any, Dict, Optional

from ..config import settings
from ..runtime_log import record_metric

logger = logging.getLogger(__name__)

# 确保内置 skills 脚本使用与后端一致的 config 目录
if not os.getenv("ZHIZHEN_CONFIG_DIR"):
    os.environ["ZHIZHEN_CONFIG_DIR"] = str(settings.config_dir)

_SKILL_PATHS = (
    settings.project_root / "skills",
    settings.project_root / "skills" / "log-query" / "scripts",
    settings.project_root / "skills" / "repo-sync" / "scripts",
    settings.project_root / "skills" / "db-readonly" / "scripts",
)
for _p in _SKILL_PATHS:
    _text = str(_p)
    if _text not in sys.path:
        sys.path.insert(0, _text)

import db_readonly  # noqa: E402
import log_query  # noqa: E402
import repo_sync  # noqa: E402

_LAST_SYNC_AT: Dict[str, float] = {}
_SYNC_CACHE_LOCK = threading.Lock()


def ensure_repo_fresh(repo: Optional[str], max_age_sec: int = 300) -> Dict[str, Any]:
    """在排查前按需增量同步目标仓库线上分支；max_age_sec 内刚同步过则跳过。"""
    if not repo:
        return {"ok": True, "skipped": True, "reason": "未指定仓库"}
    key = str(repo).strip()
    if not key:
        return {"ok": True, "skipped": True, "reason": "未指定仓库"}
    try:
        cfg = repo_sync._load_repos_config()  # noqa: SLF001
        canonical = cfg["alias_map"].get(key) or cfg["alias_map"].get(key.lower())
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": "仓库配置加载失败: %s" % exc}

    if not canonical:
        return {"ok": True, "skipped": True, "reason": "非配置仓库: %s" % key}

    repo_dir = cfg["mirror_dir"] / canonical
    mirrored = (repo_dir / ".git").exists()
    now = time.time()
    with _SYNC_CACHE_LOCK:
        last_at = _LAST_SYNC_AT.get(canonical, 0.0)
    if mirrored and max_age_sec > 0 and (now - last_at) < max_age_sec:
        return {"ok": True, "skipped": True, "repo": canonical, "reason": "近期已同步"}

    started = time.monotonic()
    try:
        res = repo_sync.sync_repos(canonical, concurrency=1)
        duration_ms = round((time.monotonic() - started) * 1000.0, 1)
        first = (res.get("results") or [{}])[0] if isinstance(res.get("results"), list) else {}
        record_metric(
            "repo_sync",
            repo=canonical,
            ok=bool(res.get("ok")),
            action=first.get("action"),
            commit_short=first.get("commit_short"),
            duration_ms=duration_ms,
            error=None if res.get("ok") else (first.get("error") or res.get("error")),
        )
        if res.get("ok"):
            with _SYNC_CACHE_LOCK:
                _LAST_SYNC_AT[canonical] = time.time()
            logger.info("线上代码仓库 %s 同步完成 (%s@%s, %.1f ms)", canonical, first.get("branch"), first.get("commit_short"), duration_ms)
        else:
            logger.warning("线上代码仓库 %s 自动同步失败: %s", canonical, res)
        return res
    except Exception as exc:  # noqa: BLE001
        duration_ms = round((time.monotonic() - started) * 1000.0, 1)
        record_metric("repo_sync", repo=canonical, ok=False, duration_ms=duration_ms, error=str(exc))
        logger.warning("线上代码仓库 %s 自动同步异常: %s", canonical, exc)
        return {"ok": False, "repo": canonical, "error": str(exc)}
