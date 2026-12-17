import os
import shutil
import subprocess

EXCLUDE_DIRS = ("node_modules", "target", "dist", ".git", "build", ".idea", "logs", ".venv", "unpackage")


def _rg_path():
    for candidate in ("/opt/homebrew/bin/rg", "/usr/local/bin/rg", "/usr/bin/rg"):
        if os.path.isfile(candidate) and os.access(candidate, os.X_OK):
            return candidate
    return shutil.which("rg")


def search(pattern, paths, glob=None, max_per_file=5, context=1, max_columns=260, timeout=60):
    """优先用 ripgrep；没有则退回 BSD/GNU grep。只读检索。"""
    rg = _rg_path()
    if rg:
        args = [
            rg, "-n", "--no-heading", "--color", "never",
            "--max-columns", str(max_columns),
            "-m", str(max_per_file), "-C", str(context),
        ]
        for directory in EXCLUDE_DIRS:
            args += ["--glob", "!**/%s/**" % directory]
        if glob:
            args += ["--glob", glob]
        args += ["-e", pattern] + paths
    else:
        args = [
            "grep", "-r", "-n", "-I", "--color=never", "-E",
            "-m", str(max_per_file), "-C", str(context),
        ]
        for directory in EXCLUDE_DIRS:
            args.append("--exclude-dir=" + directory)
        if glob:
            include = glob.replace("**/", "").lstrip("/")
            args.append("--include=" + include)
        args += ["--", pattern] + paths
    try:
        proc = subprocess.run(args, capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        return {"ok": False, "error": "检索超时"}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": "检索失败: %s" % exc}
    output = (proc.stdout or "").strip()
    stderr = (proc.stderr or "").strip()
    if proc.returncode not in (0, 1) and not output:
        return {"ok": False, "error": (stderr or "检索失败")[:500]}
    if not output:
        return {"ok": True, "count": 0, "matches": "无匹配"}
    lines = output.splitlines()
    return {"ok": True, "count": len(lines), "matches": "\n".join(lines)}
