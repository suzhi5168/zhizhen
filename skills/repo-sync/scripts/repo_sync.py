#!/usr/bin/env python3
"""智诊内置 GitLab 线上分支只读镜像同步与检索能力（CLI + Python 模块双形态）。"""

import argparse
import concurrent.futures
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

_SKILLS_DIR = str(Path(__file__).resolve().parents[2])
if _SKILLS_DIR not in sys.path:
    sys.path.insert(0, _SKILLS_DIR)

from _common.config_loader import (
    ConfigError,
    get_project_root,
    is_filled,
    load_datasources,
    load_secrets,
    mask_secrets,
    resolve_path,
)

EXCLUDE_DIRS = ("node_modules", "target", "dist", ".git", "build", ".idea", "logs", ".venv", "unpackage")
BEIJING = timezone(timedelta(hours=8))
_REPO_LOCKS: Dict[str, threading.Lock] = {}
_LOCK_GUARD = threading.Lock()


class RepoError(RuntimeError):
    """仓库配置或同步异常。"""


class _Parser(argparse.ArgumentParser):
    def error(self, message):
        raise ValueError(message)


def _now_iso() -> str:
    return datetime.now(BEIJING).isoformat(timespec="seconds")


def _repo_lock(name: str) -> threading.Lock:
    with _LOCK_GUARD:
        lock = _REPO_LOCKS.get(name)
        if lock is None:
            lock = threading.Lock()
            _REPO_LOCKS[name] = lock
        return lock


def _load_repos_config() -> Dict[str, Any]:
    ds = load_datasources()
    section = ds.get("repos")
    if not isinstance(section, dict) or not isinstance(section.get("items"), dict) or not section["items"]:
        raise RepoError("datasources.yaml 缺少 repos.items 配置")
    mirror_raw = str(section.get("mirror_dir") or "data/repos").strip()
    env_data_dir = os.getenv("ZHIZHEN_DATA_DIR", "").strip()
    if env_data_dir and not Path(mirror_raw).is_absolute():
        # 若显式指定了 ZHIZHEN_DATA_DIR 且配置为 data/xxx，则落到该数据目录下
        rel = Path(mirror_raw)
        if rel.parts and rel.parts[0] == "data":
            mirror_dir = (Path(env_data_dir).expanduser().resolve() / Path(*rel.parts[1:])).resolve()
        else:
            mirror_dir = (Path(env_data_dir).expanduser().resolve() / rel).resolve()
    else:
        mirror_dir = resolve_path(mirror_raw, get_project_root())

    base_url = str(section.get("base_url") or "").strip().rstrip("/")
    timeout_sec = max(15, int(section.get("sync_timeout_sec") or 120))
    concurrency = max(1, min(int(section.get("concurrency") or 4), 8))

    items: Dict[str, Dict[str, Any]] = {}
    alias_map: Dict[str, str] = {}
    for key, raw in section["items"].items():
        if not isinstance(raw, dict):
            continue
        name = str(key).strip()
        if not name or "/" in name or "\\" in name or name.startswith("."):
            raise RepoError("非法仓库短名: %s" % key)
        url = str(raw.get("url") or "").strip()
        if not url and base_url and raw.get("path"):
            url = base_url + "/" + str(raw["path"]).lstrip("/")
        if not url:
            raise RepoError("仓库 %s 未配置 url" % name)
        parsed = urllib.parse.urlsplit(url)
        if parsed.scheme in ("http", "https") and (parsed.username or parsed.password):
            raise RepoError("仓库 %s 的 url 禁止内嵌用户名或密码，请放 config/secrets.yaml" % name)
        branch = str(raw.get("branch") or "main").strip()
        if not branch:
            raise RepoError("仓库 %s 未配置 branch" % name)
        aliases = [str(a).strip() for a in (raw.get("aliases") or []) if str(a).strip()]
        items[name] = {
            "name": name,
            "url": url,
            "branch": branch,
            "desc": str(raw.get("desc") or "").strip(),
            "aliases": aliases,
        }
        alias_map[name] = name
        alias_map[name.lower()] = name
        for alias in aliases:
            alias_map[alias] = name
            alias_map[alias.lower()] = name

    return {
        "mirror_dir": mirror_dir,
        "meta_dir": mirror_dir / ".meta",
        "timeout_sec": timeout_sec,
        "concurrency": concurrency,
        "items": items,
        "alias_map": alias_map,
    }


def _resolve_git_credentials() -> Tuple[str, str]:
    secrets = load_secrets()
    git_sec = secrets.get("git") if isinstance(secrets.get("git"), dict) else {}
    username = os.getenv("ZHIZHEN_GIT_USERNAME", "").strip()
    if not username and is_filled(git_sec.get("username")):
        username = str(git_sec.get("username")).strip()
    if not username:
        username = "oauth2"

    token = os.getenv("ZHIZHEN_GIT_TOKEN", "").strip()
    if not token and is_filled(git_sec.get("token")):
        token = str(git_sec.get("token")).strip()
    return username, token


@contextmanager
def _git_env(username: str, token: str):
    """通过临时无密 GIT_ASKPASS 脚本传递认证，防止凭证写入磁盘或 .git/config。"""
    env = dict(os.environ)
    env["GIT_TERMINAL_PROMPT"] = "0"
    env["GCM_INTERACTIVE"] = "never"
    script_path = None
    try:
        if token:
            fd, script_path = tempfile.mkstemp(prefix="zhizhen-askpass-", suffix=".sh")
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(
                    "#!/bin/sh\n"
                    "case \"$1\" in\n"
                    "  *Username*|*username*) printf '%s\\n' \"$ZHIZHEN_ASKPASS_USER\" ;;\n"
                    "  *) printf '%s\\n' \"$ZHIZHEN_ASKPASS_PASS\" ;;\n"
                    "esac\n"
                )
            os.chmod(script_path, stat.S_IRWXU)
            env["GIT_ASKPASS"] = script_path
            env["ZHIZHEN_ASKPASS_USER"] = username
            env["ZHIZHEN_ASKPASS_PASS"] = token
        yield env
    finally:
        if script_path and os.path.exists(script_path):
            try:
                os.unlink(script_path)
            except OSError:
                pass


def _run_git(args: Sequence[str], cwd: Optional[Path], env: Dict[str, str], timeout: int, secret_values: Sequence[str]) -> Tuple[bool, str, str]:
    try:
        proc = subprocess.run(
            ["git"] + list(args),
            cwd=str(cwd) if cwd else None,
            env=env,
            capture_output=True,
            text=True,
            timeout=timeout,
        )
    except subprocess.TimeoutExpired:
        return False, "", "git 命令超时（%s 秒）" % timeout
    except FileNotFoundError:
        return False, "", "系统未安装 git 命令"
    except Exception as exc:  # noqa: BLE001
        return False, "", mask_secrets(str(exc), secret_values)

    stdout = mask_secrets((proc.stdout or "").strip(), secret_values)
    stderr = mask_secrets((proc.stderr or "").strip(), secret_values)
    return proc.returncode == 0, stdout, stderr


def _read_repo_head(repo_dir: Path) -> Dict[str, str]:
    if not (repo_dir / ".git").exists():
        return {}
    proc = subprocess.run(
        ["git", "-C", str(repo_dir), "log", "-1", "--format=%H%x1f%h%x1f%cI%x1f%s"],
        capture_output=True,
        text=True,
        timeout=15,
    )
    if proc.returncode != 0 or not proc.stdout.strip():
        return {}
    parts = proc.stdout.strip().split("\x1f")
    if len(parts) < 4:
        return {}
    return {
        "commit": parts[0],
        "commit_short": parts[1],
        "commit_date": parts[2],
        "commit_subject": parts[3][:160],
    }


def _meta_path(cfg: Dict[str, Any], name: str) -> Path:
    return cfg["meta_dir"] / ("%s.json" % name)


def _read_meta(cfg: Dict[str, Any], name: str) -> Dict[str, Any]:
    path = _meta_path(cfg, name)
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:  # noqa: BLE001
        return {}


def _write_meta(cfg: Dict[str, Any], name: str, data: Dict[str, Any]) -> None:
    cfg["meta_dir"].mkdir(parents=True, exist_ok=True)
    path = _meta_path(cfg, name)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, path)


def _resolve_repo_name(cfg: Dict[str, Any], raw_name: str) -> str:
    key = str(raw_name or "").strip()
    mapped = cfg["alias_map"].get(key) or cfg["alias_map"].get(key.lower())
    if not mapped:
        raise ValueError("未知仓库: %s，可选: %s" % (raw_name, ", ".join(sorted(cfg["items"]))))
    return mapped


def _rg_path() -> Optional[str]:
    for candidate in ("/opt/homebrew/bin/rg", "/usr/local/bin/rg", "/usr/bin/rg"):
        if os.path.isfile(candidate) and os.access(candidate, os.X_OK):
            return candidate
    return shutil.which("rg")


# ---------- 公共 Python API ----------


def list_repos() -> Dict[str, Any]:
    cfg = _load_repos_config()
    _, token = _resolve_git_credentials()
    items = []
    synced_count = 0
    for name, info in cfg["items"].items():
        repo_dir = cfg["mirror_dir"] / name
        exists = (repo_dir / ".git").exists()
        if exists:
            synced_count += 1
        head = _read_repo_head(repo_dir) if exists else {}
        meta = _read_meta(cfg, name)
        items.append(
            {
                "name": name,
                "desc": info["desc"],
                "url": info["url"],
                "branch": info["branch"],
                "aliases": info["aliases"],
                "mirrored": exists,
                "commit_short": head.get("commit_short") or meta.get("commit_short") or "",
                "commit_date": head.get("commit_date") or meta.get("commit_date") or "",
                "commit_subject": head.get("commit_subject") or meta.get("commit_subject") or "",
                "synced_at": meta.get("synced_at") or "",
            }
        )
    return {
        "ok": True,
        "mirror_dir": str(cfg["mirror_dir"]),
        "token_configured": bool(token),
        "total": len(items),
        "mirrored": synced_count,
        "repos": items,
    }


def test_connection(repo: Optional[str] = None) -> Dict[str, Any]:
    """使用 git ls-remote --heads 验证内网 GitLab 连通性与只读 Token 权限。"""
    started = time.monotonic()
    cfg = _load_repos_config()
    target = _resolve_repo_name(cfg, repo) if repo else next(iter(cfg["items"].keys()))
    info = cfg["items"][target]
    username, token = _resolve_git_credentials()
    secrets = [token] if token else []
    with _git_env(username, token) as env:
        ok, stdout, stderr = _run_git(
            ["ls-remote", "--heads", info["url"], info["branch"]],
            cwd=None,
            env=env,
            timeout=min(cfg["timeout_sec"], 30),
            secret_values=secrets,
        )
    latency_ms = max(1, int((time.monotonic() - started) * 1000))
    if not ok:
        hint = "（未配置 git token，请在 config/secrets.yaml 填写只读 Token）" if not token else ""
        return {
            "ok": False,
            "repo": target,
            "url": info["url"],
            "branch": info["branch"],
            "token_configured": bool(token),
            "latency_ms": latency_ms,
            "error": (stderr or "git ls-remote 失败")[:300] + hint,
        }
    commit = ""
    for line in stdout.splitlines():
        parts = line.split()
        if parts:
            commit = parts[0]
            break
    if not commit:
        return {
            "ok": False,
            "repo": target,
            "url": info["url"],
            "branch": info["branch"],
            "token_configured": bool(token),
            "latency_ms": latency_ms,
            "error": "远端未找到分支 %s" % info["branch"],
        }
    return {
        "ok": True,
        "repo": target,
        "url": info["url"],
        "branch": info["branch"],
        "remote_commit": commit,
        "remote_commit_short": commit[:10],
        "token_configured": bool(token),
        "latency_ms": latency_ms,
    }


def _sync_single(cfg: Dict[str, Any], name: str) -> Dict[str, Any]:
    started = time.monotonic()
    info = cfg["items"][name]
    repo_dir = cfg["mirror_dir"] / name
    username, token = _resolve_git_credentials()
    secrets = [token] if token else []
    timeout = cfg["timeout_sec"]

    with _repo_lock(name):
        cfg["mirror_dir"].mkdir(parents=True, exist_ok=True)
        with _git_env(username, token) as env:
            if not (repo_dir / ".git").exists():
                if repo_dir.exists():
                    shutil.rmtree(repo_dir, ignore_errors=True)
                ok, _, stderr = _run_git(
                    [
                        "clone",
                        "--depth",
                        "1",
                        "--single-branch",
                        "--branch",
                        info["branch"],
                        info["url"],
                        str(repo_dir),
                    ],
                    cwd=cfg["mirror_dir"],
                    env=env,
                    timeout=timeout,
                    secret_values=secrets,
                )
                action = "clone"
                if not ok:
                    return {
                        "ok": False,
                        "repo": name,
                        "branch": info["branch"],
                        "action": action,
                        "latency_ms": max(1, int((time.monotonic() - started) * 1000)),
                        "error": (stderr or "git clone 失败")[:400],
                    }
            else:
                action = "fetch"
                _run_git(["remote", "set-url", "origin", info["url"]], cwd=repo_dir, env=env, timeout=15, secret_values=secrets)
                ok, _, stderr = _run_git(
                    ["fetch", "--depth", "1", "origin", info["branch"]],
                    cwd=repo_dir,
                    env=env,
                    timeout=timeout,
                    secret_values=secrets,
                )
                if not ok:
                    return {
                        "ok": False,
                        "repo": name,
                        "branch": info["branch"],
                        "action": action,
                        "latency_ms": max(1, int((time.monotonic() - started) * 1000)),
                        "error": (stderr or "git fetch 失败")[:400],
                    }
                ok, _, stderr = _run_git(
                    ["checkout", "-B", info["branch"], "FETCH_HEAD"],
                    cwd=repo_dir,
                    env=env,
                    timeout=30,
                    secret_values=secrets,
                )
                if not ok:
                    return {
                        "ok": False,
                        "repo": name,
                        "branch": info["branch"],
                        "action": action,
                        "latency_ms": max(1, int((time.monotonic() - started) * 1000)),
                        "error": (stderr or "git checkout 失败")[:400],
                    }
                _run_git(["reset", "--hard", "FETCH_HEAD"], cwd=repo_dir, env=env, timeout=30, secret_values=secrets)
                _run_git(["clean", "-fd"], cwd=repo_dir, env=env, timeout=30, secret_values=secrets)

        head = _read_repo_head(repo_dir)
        synced_at = _now_iso()
        meta = {
            "repo": name,
            "branch": info["branch"],
            "commit": head.get("commit") or "",
            "commit_short": head.get("commit_short") or "",
            "commit_date": head.get("commit_date") or "",
            "commit_subject": head.get("commit_subject") or "",
            "synced_at": synced_at,
        }
        _write_meta(cfg, name, meta)
        return {
            "ok": True,
            "repo": name,
            "branch": info["branch"],
            "action": action,
            "commit_short": meta["commit_short"],
            "commit_date": meta["commit_date"],
            "synced_at": synced_at,
            "latency_ms": max(1, int((time.monotonic() - started) * 1000)),
        }


def sync_repos(repo: str = "all", concurrency: Optional[int] = None) -> Dict[str, Any]:
    cfg = _load_repos_config()
    if not repo or str(repo).strip().lower() == "all":
        targets = list(cfg["items"].keys())
    else:
        raw_parts = [p.strip() for p in str(repo).split(",") if p.strip()]
        targets = list(dict.fromkeys(_resolve_repo_name(cfg, p) for p in raw_parts))

    workers = max(1, min(int(concurrency or cfg["concurrency"]), len(targets), 8))
    results: List[Dict[str, Any]] = []
    if workers == 1:
        for name in targets:
            results.append(_sync_single(cfg, name))
    else:
        with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as pool:
            fmap = {pool.submit(_sync_single, cfg, name): name for name in targets}
            for future in concurrent.futures.as_completed(fmap):
                results.append(future.result())
        order_idx = {name: idx for idx, name in enumerate(targets)}
        results.sort(key=lambda item: order_idx.get(item.get("repo", ""), 999))

    succeeded = sum(1 for r in results if r.get("ok"))
    failed = len(results) - succeeded
    return {
        "ok": failed == 0,
        "mirror_dir": str(cfg["mirror_dir"]),
        "total": len(results),
        "succeeded": succeeded,
        "failed": failed,
        "results": results,
    }


def search_code(
    pattern: str,
    repo: Optional[str] = None,
    glob: Optional[str] = None,
    max_per_file: int = 5,
    context: int = 1,
    max_columns: int = 260,
    timeout: int = 60,
) -> Dict[str, Any]:
    text_pattern = str(pattern or "").strip()
    if not text_pattern:
        return {"ok": False, "error": "pattern 不能为空"}
    cfg = _load_repos_config()
    mirror_dir: Path = cfg["mirror_dir"]

    if repo:
        target = _resolve_repo_name(cfg, repo)
        target_names = [target]
    else:
        target_names = list(cfg["items"].keys())

    existing_dirs: List[str] = []
    missing_names: List[str] = []
    versions: Dict[str, str] = {}
    for name in target_names:
        repo_dir = mirror_dir / name
        if (repo_dir / ".git").exists():
            existing_dirs.append(str(repo_dir))
            head = _read_repo_head(repo_dir)
            versions[name] = "%s@%s" % (cfg["items"][name]["branch"], head.get("commit_short") or "unknown")
        else:
            missing_names.append(name)

    if not existing_dirs:
        return {
            "ok": False,
            "error": "镜像目录为空，请先执行 repo_sync.py sync 同步线上代码",
            "missing_repos": missing_names,
        }

    limit = max(1, min(int(max_per_file or 5), 20))
    ctx = max(0, min(int(context if context is not None else 1), 5))
    rg = _rg_path()
    if rg:
        args = [
            rg,
            "-n",
            "--no-heading",
            "--color",
            "never",
            "--max-columns",
            str(max_columns),
            "-m",
            str(limit),
            "-C",
            str(ctx),
        ]
        for directory in EXCLUDE_DIRS:
            args += ["--glob", "!**/%s/**" % directory]
        if glob:
            args += ["--glob", str(glob)]
        args += ["-e", text_pattern] + existing_dirs
    else:
        args = [
            "grep",
            "-r",
            "-n",
            "-I",
            "--color=never",
            "-E",
            "-m",
            str(limit),
            "-C",
            str(ctx),
        ]
        for directory in EXCLUDE_DIRS:
            args.append("--exclude-dir=" + directory)
        if glob:
            include = str(glob).replace("**/", "").lstrip("/")
            args.append("--include=" + include)
        args += ["--", text_pattern] + existing_dirs

    try:
        proc = subprocess.run(args, capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        return {"ok": False, "error": "代码检索超时"}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": "代码检索失败: %s" % exc}

    raw_out = (proc.stdout or "").strip()
    raw_err = (proc.stderr or "").strip()
    if proc.returncode not in (0, 1) and not raw_out:
        return {"ok": False, "error": (raw_err or "代码检索失败")[:500]}

    prefix = str(mirror_dir).rstrip("/") + "/"
    lines = [line.replace(prefix, "") for line in raw_out.splitlines()] if raw_out else []
    matches = "\n".join(lines)
    payload: Dict[str, Any] = {
        "ok": True,
        "engine": "rg" if rg else "grep",
        "count": len(lines),
        "versions": versions,
        "matches": matches[:6000] if lines else "无匹配",
        "truncated": len(matches) > 6000,
    }
    if missing_names:
        payload["missing_repos"] = missing_names
    return payload


def read_code_file(path: str, start_line: int = 1, max_lines: int = 400) -> Dict[str, Any]:
    cfg = _load_repos_config()
    mirror_dir: Path = cfg["mirror_dir"].resolve()
    raw_text = str(path or "").strip()
    if not raw_text:
        return {"ok": False, "error": "path 不能为空"}
    raw_path = Path(raw_text)
    target = raw_path if raw_path.is_absolute() else (mirror_dir / raw_path)
    try:
        target = target.resolve()
    except Exception:  # noqa: BLE001
        return {"ok": False, "error": "非法路径"}

    if target == mirror_dir or mirror_dir not in target.parents:
        return {"ok": False, "error": "只允许读取镜像目录内的代码文件"}

    rel = target.relative_to(mirror_dir)
    if ".git" in rel.parts or (rel.parts and rel.parts[0] == ".meta"):
        return {"ok": False, "error": "禁止读取仓库元数据文件"}
    if not target.is_file():
        return {"ok": False, "error": "文件不存在: %s" % rel.as_posix()}

    try:
        raw_bytes = target.read_bytes()
    except OSError as exc:
        return {"ok": False, "error": "读取失败: %s" % exc}
    if b"\x00" in raw_bytes[:4096]:
        return {"ok": False, "error": "不支持读取二进制文件"}

    lines = raw_bytes.decode("utf-8", errors="replace").splitlines()
    start = max(1, int(start_line or 1))
    limit = max(1, min(int(max_lines or 400), 800))
    selected = lines[start - 1 : start - 1 + limit]
    numbered_lines = []
    line_clipped = False
    content_size = 0
    for idx, line in enumerate(selected):
        block = "%4d| %s" % (start + idx, line)
        addition = len(block) + (1 if numbered_lines else 0)
        if content_size + addition > 14000:
            if not numbered_lines:
                numbered_lines.append(block[:14000])
                line_clipped = True
            break
        numbered_lines.append(block)
        content_size += addition
    numbered = "\n".join(numbered_lines)
    shown_lines = len(numbered_lines)
    end_line = start + shown_lines - 1 if shown_lines else start

    repo_name = rel.parts[0] if rel.parts else ""
    repo_info = cfg["items"].get(repo_name) or {}
    head = _read_repo_head(mirror_dir / repo_name) if repo_name in cfg["items"] else {}
    return {
        "ok": True,
        "path": rel.as_posix(),
        "repo": repo_name,
        "branch": repo_info.get("branch") or "",
        "commit_short": head.get("commit_short") or "",
        "total_lines": len(lines),
        "start_line": start,
        "end_line": end_line,
        "shown_lines": shown_lines,
        "truncated": bool(end_line < len(lines) or line_clipped),
        "next_start_line": end_line + 1 if end_line < len(lines) else None,
        "content": numbered,
    }


# ---------- CLI ----------


def _emit(payload: Dict[str, Any], code: int = 0) -> int:
    print(json.dumps(payload, ensure_ascii=False, indent=2, default=str))
    return code


def _make_parser() -> _Parser:
    parser = _Parser(prog="repo_sync.py", description="智诊线上代码镜像同步与只读检索脚本")
    sub = parser.add_subparsers(dest="command", required=True, parser_class=_Parser)

    sub.add_parser("list", help="列出配置的仓库与镜像状态")

    p_test = sub.add_parser("test", help="测试 GitLab 连通性与只读 Token 权限")
    p_test.add_argument("--repo", default=None, help="指定仓库短名，默认取第一个")

    p_sync = sub.add_parser("sync", help="同步线上分支到本地只读镜像")
    p_sync.add_argument("--repo", default="all", help="仓库短名、逗号分隔列表或 all")
    p_sync.add_argument("--concurrency", type=int, default=None, help="并发数 1-8")

    p_search = sub.add_parser("search", help="在本地线上镜像内检索代码")
    p_search.add_argument("pattern", help="检索词或正则")
    p_search.add_argument("--repo", default=None, help="限定仓库短名或别名")
    p_search.add_argument("--glob", default=None, help="文件过滤，如 *.java")
    p_search.add_argument("--max-per-file", type=int, default=5)
    p_search.add_argument("--context", type=int, default=1)

    p_read = sub.add_parser("read", help="按行读取本地镜像代码文件")
    p_read.add_argument("path", help="相对镜像目录的路径，如 user/pom.xml")
    p_read.add_argument("--start-line", type=int, default=1)
    p_read.add_argument("--max-lines", type=int, default=400)
    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    try:
        opts = _make_parser().parse_args(argv)
        if opts.command == "list":
            return _emit(list_repos())
        if opts.command == "test":
            payload = test_connection(opts.repo)
            return _emit(payload, 0 if payload.get("ok") else 1)
        if opts.command == "sync":
            payload = sync_repos(opts.repo, concurrency=opts.concurrency)
            return _emit(payload, 0 if payload.get("ok") else 1)
        if opts.command == "search":
            payload = search_code(
                opts.pattern,
                repo=opts.repo,
                glob=opts.glob,
                max_per_file=opts.max_per_file,
                context=opts.context,
            )
            return _emit(payload, 0 if payload.get("ok") else 1)
        if opts.command == "read":
            payload = read_code_file(opts.path, start_line=opts.start_line, max_lines=opts.max_lines)
            return _emit(payload, 0 if payload.get("ok") else 1)
        return _emit({"ok": False, "error": "未知命令"}, 2)
    except ValueError as exc:
        return _emit({"ok": False, "error": "参数错误: %s" % exc}, 2)
    except (RepoError, ConfigError) as exc:
        return _emit({"ok": False, "error": str(exc)}, 1)
    except Exception as exc:  # noqa: BLE001
        return _emit({"ok": False, "error": "代码同步或检索异常 (%s)" % type(exc).__name__}, 1)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
