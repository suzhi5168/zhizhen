import json

from ..config import settings


def search_cases(keyword, limit=5):
    keyword = (keyword or "").strip()
    if not keyword:
        return {"ok": False, "error": "keyword 为空"}
    results = []
    for path in sorted(settings.cases_dir.glob("*.json")):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            continue
        question = data.get("question") or ""
        title = data.get("report_title") or ""
        report = data.get("report") or ""
        conclusion = data.get("conclusion") or ""
        haystack = " ".join([question, title, report, conclusion])
        if keyword not in haystack:
            continue
        position = haystack.find(keyword)
        snippet = haystack[max(0, position - 80) : position + 160].replace("\n", " ")
        results.append(
            {
                "id": data.get("id"),
                "created_at": data.get("created_at"),
                "question": question[:120],
                "title": title[:80],
                "conclusion": conclusion[:200],
                "snippet": snippet,
                "hits": haystack.count(keyword),
            }
        )
    results.sort(key=lambda item: item["hits"], reverse=True)
    top = results[: max(1, min(int(limit or 5), 10))]
    return {"ok": True, "count": len(results), "cases": top}
