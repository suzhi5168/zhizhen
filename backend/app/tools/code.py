"""线上代码取证工具：直调智诊内置 skills/repo-sync 线上分支只读镜像。"""

import re
from pathlib import Path
from typing import Optional

from ..config import settings
from .skills import ensure_repo_fresh, repo_sync

# 兼容历史案卷中遗留的旧路径前缀，映射到新镜像短名
_LEGACY_PREFIX_MAP = (
    ("roki-aio-java/roki-aio-user/", "user/"),
    ("roki-aio-java/roki-aio-article/", "article/"),
    ("roki-aio-java/roki-aio-product/", "product/"),
    ("roki-aio-java/roki-aio-cookbook/", "cookbook/"),
    ("roki-aio-java/roki-aio-ai/", "ai/"),
    ("roki-aio-java/roki-aio-service/", "service/"),
    ("roki-aio-java/roki_aio_goods/", "goods/"),
    ("roki-aio-java/roki-aio-goods/", "goods/"),
    ("roki-aio-java/roki-aio-gateway/", "gateway/"),
    ("roki-aio-java/roki-aio-parent/", "parent/"),
    ("roki-aio-user/", "user/"),
    ("roki-aio-article/", "article/"),
    ("roki-aio-product/", "product/"),
    ("roki-aio-cookbook/", "cookbook/"),
    ("roki-aio-ai/", "ai/"),
    ("roki-aio-service/", "service/"),
    ("roki_aio_goods/", "goods/"),
    ("roki-aio-gateway/", "gateway/"),
    ("roki-aio-parent/", "parent/"),
    ("aio-mini-program/", "mini/"),
    ("roki-aio-management-web/", "web/"),
)

_ABS_ROBAM_RE = re.compile(r"^/Users/[^/]+/robam/")


def normalize_code_path(raw_path: str) -> str:
    """将历史工作区路径或绝对路径规整为镜像相对路径（如 user/src/...）。"""
    text = str(raw_path or "").strip().replace("\\", "/")
    if not text:
        return ""
    text = _ABS_ROBAM_RE.sub("", text)
    try:
        mirror_prefix = str(repo_sync._load_repos_config()["mirror_dir"]).rstrip("/") + "/"  # noqa: SLF001
        if text.startswith(mirror_prefix):
            text = text[len(mirror_prefix) :]
    except Exception:  # noqa: BLE001
        pass
    for old_prefix, new_prefix in _LEGACY_PREFIX_MAP:
        if text.startswith(old_prefix):
            return new_prefix + text[len(old_prefix) :]
    return text.lstrip("/")


def infer_repo_from_path(rel_path: str) -> Optional[str]:
    norm = normalize_code_path(rel_path)
    if not norm:
        return None
    head = norm.split("/", 1)[0]
    try:
        cfg = repo_sync._load_repos_config()  # noqa: SLF001
        return cfg["alias_map"].get(head) or cfg["alias_map"].get(head.lower())
    except Exception:  # noqa: BLE001
        return None


def is_readable_code_path(raw_path: str) -> bool:
    norm = normalize_code_path(raw_path)
    if not norm:
        return False
    try:
        mirror_dir = repo_sync._load_repos_config()["mirror_dir"].resolve()  # noqa: SLF001
        target = (mirror_dir / norm).resolve()
        if target == mirror_dir or mirror_dir not in target.parents:
            return False
        rel = target.relative_to(mirror_dir)
        if ".git" in rel.parts or (rel.parts and rel.parts[0] == ".meta"):
            return False
        return target.is_file()
    except Exception:  # noqa: BLE001
        return False


def search_code(pattern, repo=None, glob=None, max_results=5):
    if not pattern:
        return {"ok": False, "error": "pattern 为空"}
    if repo and settings.patrol_auto_sync_repos:
        ensure_repo_fresh(str(repo), max_age_sec=300)
    try:
        return repo_sync.search_code(
            pattern=str(pattern),
            repo=str(repo) if repo else None,
            glob=str(glob) if glob else None,
            max_per_file=max(1, min(int(max_results or 5), 20)),
            context=1,
            timeout=60,
        )
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": str(exc)}


def read_file(path, max_lines=400, start_line=1):
    norm = normalize_code_path(str(path or ""))
    if not norm:
        return {"ok": False, "error": "path 不能为空"}
    repo_name = infer_repo_from_path(norm)
    if repo_name and settings.patrol_auto_sync_repos and not is_readable_code_path(norm):
        ensure_repo_fresh(repo_name, max_age_sec=300)
    try:
        return repo_sync.read_code_file(
            path=norm,
            start_line=max(1, int(start_line or 1)),
            max_lines=max(1, min(int(max_lines or 400), 800)),
        )
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": str(exc)}
