import re
import time
from pathlib import Path

from ..config import settings
from ..redact import redact

CATEGORY_NAMES = [
    "用户反馈功能问题",
    "第三方同步与对账",
    "运营改数据",
    "运营取数与核对",
    "日志报错与告警",
    "安全",
]

# 标题关键词表，按顺序匹配，先命中先生效；都分不出时归「用户反馈功能问题」。
CATEGORY_KEYWORDS = [
    ("安全", ("安全", "泄露", "越权", "注入", "攻击", "漏洞", "敏感", "风控", "黑产", "盗号", "加密", "校验")),
    (
        "运营改数据",
        ("改数据", "修改", "重置", "修正", "回滚", "补发", "清空", "合并", "合卡", "换绑", "注销", "解绑", "改为", "删除", "作废", "数据修复"),
    ),
    (
        "第三方同步与对账",
        ("第三方", "中台", "CRM", "crm", "会员", "同步", "对账", "推送", "分销", "发票", "PLM", "plm", "人人秀", "token", "回执", "物流", "短信", "支付", "退款"),
    ),
    (
        "运营取数与核对",
        ("取数", "核对", "统计", "汇总", "导出", "清单", "数量", "差异", "比对", "盘点", "分布"),
    ),
    (
        "日志报错与告警",
        ("告警", "NPE", "异常", "报错", "超时", "ERROR", "error", "日志", "堆栈", "110099", "110098", "失败", "崩溃"),
    ),
]

RECURRING_PATTERNS = (
    "改为待预约",
    "改绑",
    "合卡",
    "补发",
    "推送失败",
    "分销未发货",
    "会员号缺失",
    "积分显示",
    "签到",
    "取数",
    "核对",
    "埋点",
    "超时",
    "告警",
    "token",
    "对账",
)

_CACHE = {"ts": 0.0, "data": None}
_CACHE_TTL = 60


def _title(path):
    try:
        lines = Path(path).read_text(encoding="utf-8", errors="ignore").splitlines()
    except Exception:  # noqa: BLE001
        lines = []
    for line in lines[:40]:
        text = line.strip()
        if text.startswith("#"):
            title = text.lstrip("#").strip()
            if title:
                return title
    name = Path(path).stem
    if name == "记录":
        name = Path(path).parent.name
    return re.sub(r"^\d{4}-\d{2}-\d{2}-", "", name)


def _status(path):
    try:
        lines = Path(path).read_text(encoding="utf-8", errors="ignore").splitlines()
    except Exception:  # noqa: BLE001
        return "未知"
    for line in lines[:40]:
        match = re.search(r"状态\s*[:：]\s*(处理中|等外部|已结案)", line)
        if match:
            return match.group(1)
    return "未知"


def _month(path):
    text = Path(path).parent.name if Path(path).name == "记录.md" else Path(path).stem
    match = re.match(r"^(\d{4}-\d{2})", text)
    if match:
        return match.group(1)
    parent = Path(path).parent.name
    if re.match(r"^\d{4}-\d{2}$", parent):
        return parent
    return "未知"


def classify(title):
    for category, keywords in CATEGORY_KEYWORDS:
        for keyword in keywords:
            if keyword.lower() in title.lower():
                return category
    return "用户反馈功能问题"


def _collect_records():
    root = settings.records_dir.resolve()
    grouped = {}
    if root.is_dir():
        for path in sorted(root.rglob("*.md")):
            if path.name == "记录.md":
                key = str(path.parent)
            else:
                # 只认「排查/YYYY-MM/YYYY-MM-DD-短名.md」这种记录本身，
                # 需求目录里的其它 md（整改方案、说明等）不算一条排查。
                if path.parent.parent != root:
                    continue
                if not re.match(r"^\d{4}-\d{2}-\d{2}-", path.name):
                    continue
                key = str(path.with_suffix(""))
            grouped.setdefault(key, []).append(path)

    records = []
    for key, paths in grouped.items():
        dir_record = Path(key) / "记录.md"
        standalone = Path(key + ".md")
        if dir_record.is_file():
            path = dir_record
        elif standalone.is_file():
            path = standalone
        else:
            path = paths[0]
        records.append(path)
    return records


def scan(force=False):
    cached = _CACHE.get("data")
    if not force and cached is not None and time.time() - _CACHE["ts"] < _CACHE_TTL:
        return cached

    months = {}
    category_counts = {name: 0 for name in CATEGORY_NAMES}
    category_examples = {name: [] for name in CATEGORY_NAMES}
    recurring = {pattern: [] for pattern in RECURRING_PATTERNS}
    open_items = []
    total = 0

    for path in _collect_records():
        total += 1
        title = redact(_title(path))
        status = _status(path)
        month = _month(path)
        months[month] = months.get(month, 0) + 1
        category = classify(title)
        category_counts[category] = category_counts.get(category, 0) + 1
        if len(category_examples.get(category, [])) < 3:
            category_examples.setdefault(category, []).append(title)
        for pattern in RECURRING_PATTERNS:
            if pattern.lower() in title.lower():
                recurring[pattern].append(title)
        if status != "已结案":
            try:
                relative = "records/" + path.resolve().relative_to(settings.records_dir.resolve()).as_posix()
            except Exception:  # noqa: BLE001
                relative = str(path)
            open_items.append({"title": title, "status": status, "path": redact(relative)})

    month_items = [{"month": month, "count": count} for month, count in sorted(months.items())]
    category_items = [
        {"name": name, "count": category_counts.get(name, 0), "examples": category_examples.get(name, [])}
        for name in CATEGORY_NAMES
    ]
    recurring_items = [
        {"pattern": pattern, "count": len(titles), "titles": titles[:10]}
        for pattern, titles in recurring.items()
        if len(titles) >= 2
    ]
    recurring_items.sort(key=lambda item: item["count"], reverse=True)
    open_items.sort(key=lambda item: item["path"], reverse=True)

    data = {
        "total": total,
        "months": month_items,
        "categories": category_items,
        "recurring": recurring_items,
        "open": open_items,
    }
    _CACHE["ts"] = time.time()
    _CACHE["data"] = data
    return data
