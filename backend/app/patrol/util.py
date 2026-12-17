import json
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path

BEIJING = timezone(timedelta(hours=8))


def now_dt():
    return datetime.now(BEIJING)


def now_iso():
    return now_dt().isoformat(timespec="seconds")


def ts_to_iso(value):
    try:
        return datetime.fromtimestamp(float(value), BEIJING).isoformat(timespec="seconds")
    except Exception:  # noqa: BLE001
        return now_iso()


def iso_to_ts(value):
    if value is None:
        return 0.0
    if isinstance(value, (int, float)):
        return float(value)
    text = str(value).strip()
    if not text:
        return 0.0
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        return datetime.fromisoformat(text).timestamp()
    except Exception:  # noqa: BLE001
        pass
    for fmt in ("%Y-%m-%d %H:%M:%S.%f", "%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S.%f"):
        try:
            return datetime.strptime(text, fmt).replace(tzinfo=BEIJING).timestamp()
        except Exception:  # noqa: BLE001
            continue
    return 0.0


def log_time_to_iso(value):
    if not value:
        return now_iso()
    text = str(value).strip()
    for fmt in ("%Y-%m-%d %H:%M:%S.%f", "%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S.%f", "%Y-%m-%dT%H:%M:%S"):
        try:
            return datetime.strptime(text, fmt).replace(tzinfo=BEIJING).isoformat(timespec="milliseconds")
        except Exception:  # noqa: BLE001
            continue
    ts = iso_to_ts(text)
    if ts:
        return ts_to_iso(ts)
    return now_iso()


def read_json(path, default):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return default


def atomic_write_json(path, data):
    """先写临时文件再改名，避免进程中断留下半个 JSON。"""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(target.name + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(str(tmp), str(target))


def mean(values):
    if not values:
        return 0.0
    return float(sum(values)) / float(len(values))
