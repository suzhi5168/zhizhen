"""只读检索智诊文档及同工作区的 robam 知识与排查记录。"""

from pathlib import Path
from typing import List, Optional, Tuple

from ..config import settings
from .search import search


def _doc_roots() -> List[Tuple[str, Path]]:
    roots: List[Tuple[str, Path]] = [
        ("knowledge", settings.knowledge_dir.resolve()),
        ("records", settings.records_dir.resolve()),
    ]
    workspace = settings.project_root.parent
    if (workspace / "AGENTS.md").is_file():
        roots.extend([
            ("robam-knowledge", workspace / "知识"),
            ("robam-records", workspace / "排查"),
        ])
    return roots


def search_knowledge(keyword, max_results=4):
    if not keyword:
        return {"ok": False, "error": "keyword 为空"}
    existing = [str(root) for _, root in _doc_roots() if root.is_dir()]
    if not existing:
        return {"ok": True, "count": 0, "matches": "无匹配（知识库与归档目录尚未有文档）"}
    result = search(
        str(keyword),
        existing,
        glob="*.md",
        max_per_file=max(1, min(int(max_results or 4), 10)),
        context=2,
        timeout=30,
    )
    if not result.get("ok"):
        return result
    matches = str(result.get("matches") or "")
    for alias, root in _doc_roots():
        prefix = str(root).rstrip("/") + "/"
        matches = matches.replace(prefix, alias + "/")
    return {
        "ok": True,
        "count": result.get("count", 0),
        "matches": matches[:7000],
        "truncated": len(matches) > 7000,
    }


def _bounded_numbered(lines, start, limit, char_limit=14000):
    selected = []
    line_clipped = False
    total = 0
    for index, line in enumerate(lines[:limit]):
        block = "%4d| %s" % (start + index, line)
        addition = len(block) + (1 if selected else 0)
        if total + addition > char_limit:
            if not selected:
                selected.append(block[:char_limit])
                line_clipped = True
            break
        selected.append(block)
        total += addition
    return "\n".join(selected), len(selected), line_clipped


def _resolve_doc_path(raw_path: str) -> Optional[Path]:
    text = str(raw_path or "").strip().replace("\\", "/")
    if not text:
        return None
    # 兼容中文前缀与英文前缀
    roots = dict(_doc_roots())
    prefix_map = {alias: (root,) for alias, root in roots.items()}
    prefix_map["知识"] = (roots.get("robam-knowledge", roots["knowledge"]), roots["knowledge"])
    prefix_map["排查"] = (roots.get("robam-records", roots["records"]), roots["records"])
    candidate: Optional[Path] = None
    for prefix, bases in prefix_map.items():
        if text.startswith(prefix + "/"):
            relative = text[len(prefix) + 1:]
            candidate = next((base / relative for base in bases if (base / relative).is_file()), bases[0] / relative)
            break
    if candidate is None:
        p = Path(text)
        if p.is_absolute():
            candidate = p
        else:
            # 依次在 knowledge_dir 与 records_dir 查找
            for _, root in _doc_roots():
                probe = root / text
                if probe.is_file():
                    candidate = probe
                    break
            if candidate is None:
                candidate = settings.knowledge_dir / text
    try:
        resolved = candidate.resolve()
    except Exception:  # noqa: BLE001
        return None
    allowed_roots = [root.resolve() for root in roots.values()]
    if resolved.suffix.lower() != ".md" or not any(r in resolved.parents for r in allowed_roots):
        return None
    return resolved


def read_doc(path, max_lines=400, start_line=1):
    resolved = _resolve_doc_path(str(path or ""))
    if resolved is None:
        return {"ok": False, "error": "只允许读取智诊及 robam 知识库、排查记录目录内的 Markdown 文档"}
    if not resolved.is_file():
        return {"ok": False, "error": "文档不存在: %s" % path}
    try:
        raw = resolved.read_bytes()
    except OSError as exc:
        return {"ok": False, "error": "读取失败: %s" % exc}
    if b"\x00" in raw[:4096]:
        return {"ok": False, "error": "二进制文件不支持"}
    lines = raw.decode("utf-8", errors="replace").splitlines()
    start = max(1, int(start_line or 1))
    limit = max(1, min(int(max_lines or 400), 800))
    selected = lines[start - 1 : start - 1 + limit]
    numbered, shown_lines, line_clipped = _bounded_numbered(selected, start, limit)
    end_line = start + shown_lines - 1 if shown_lines else start
    has_more = end_line < len(lines)
    display = str(resolved)
    for alias, root in _doc_roots():
        prefix = str(root).rstrip("/") + "/"
        if display.startswith(prefix):
            display = alias + "/" + display[len(prefix) :]
            break
    return {
        "ok": True,
        "path": display,
        "total_lines": len(lines),
        "start_line": start,
        "end_line": end_line,
        "shown_lines": shown_lines,
        "truncated": bool(has_more or line_clipped),
        "next_start_line": end_line + 1 if has_more else None,
        "content": numbered,
    }
